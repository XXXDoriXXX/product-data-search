import asyncio
import ipaddress
import json
import shutil
import socket
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import fakeredis
import pytest
from tests.local_server import HITS, local_server

from pds.domain import FetchRequest, FetchResult
from pds.fetch.base import HarvestedCookies, ProxySession
from pds.fetch.guard import AddressPolicy
from pds.fetch.levels import CurlCffiFetcher, HttpxFetcher, PatchrightFetcher
from pds.fetch.queue import QueueFetchClient
from pds.fetch.worker import FetchWorker
from pds.mocks import FixtureFetchClient

DIRECT = ProxySession("direct")


@pytest.fixture(scope="module")
def server() -> Iterator[str]:
    with local_server() as url:
        yield url


def _chromium_installed() -> bool:
    cache = Path.home() / "Library" / "Caches" / "ms-playwright"
    linux_cache = Path.home() / ".cache" / "ms-playwright"
    return any(p.exists() and any(p.glob("chromium*")) for p in (cache, linux_cache)) or bool(
        shutil.which("chromium")
    )


async def test_httpx_level_fetches_page(server: str) -> None:
    fetcher = HttpxFetcher()
    result, harvested = await fetcher.fetch(FetchRequest(url=f"{server}/product"), DIRECT, None, 5)
    await fetcher.close()
    assert result.ok
    assert "RB38T600FSA" in result.body
    assert harvested is None


async def test_httpx_level_flags_challenge_as_blocked(server: str) -> None:
    fetcher = HttpxFetcher()
    result, _ = await fetcher.fetch(FetchRequest(url=f"{server}/challenge"), DIRECT, None, 5)
    await fetcher.close()
    assert result.blocked
    assert not result.ok


async def test_curl_level_sends_harvested_cookies_and_user_agent(server: str) -> None:
    fetcher = CurlCffiFetcher()
    blocked, _ = await fetcher.fetch(FetchRequest(url=f"{server}/needs-cookie"), DIRECT, None, 5)
    assert blocked.blocked
    cookies = HarvestedCookies({"session": "ok"}, "HarvestedAgent/1.0", "direct")
    result, _ = await fetcher.fetch(FetchRequest(url=f"{server}/needs-cookie"), DIRECT, cookies, 5)
    assert result.ok
    ua, _ = await fetcher.fetch(FetchRequest(url=f"{server}/ua"), DIRECT, cookies, 5)
    assert json.loads(ua.body)["ua"] == "HarvestedAgent/1.0"


@pytest.mark.skipif(not _chromium_installed(), reason="Patchright Chromium is not installed")
async def test_patchright_level_renders_js_captures_json_and_harvests_cookies(server: str) -> None:
    fetcher = PatchrightFetcher()
    try:
        result, harvested = await fetcher.fetch(
            FetchRequest(url=f"{server}/scripted", capture_json=True, render_wait_selector="#ready"),
            DIRECT,
            None,
            20,
        )
    finally:
        await fetcher.close()
    assert result.ok, result.error
    assert "RB38T600FSA/UA" in result.body
    assert any(item["url"].endswith("/api/product") for item in result.captured_json)
    assert harvested is not None
    assert harvested.cookies == {"session": "ok"}
    assert harvested.user_agent


async def test_queue_client_round_trips_through_worker(redis: fakeredis.FakeAsyncRedis) -> None:
    backend = FixtureFetchClient({"https://shop.ua/p": "<html>product</html>"})
    worker = FetchWorker(redis, backend, concurrency=2, name="test-worker")
    await redis.set("fetch:worker:test-worker", "1")
    client = QueueFetchClient(redis, timeout_s=5)

    runner = asyncio.create_task(worker.run())
    try:
        result = await client.fetch(FetchRequest(url="https://shop.ua/p"))
    finally:
        worker.stop()
        await runner
    assert result.ok
    assert result.body == "<html>product</html>"


async def test_queue_client_fails_fast_without_workers(redis: fakeredis.FakeAsyncRedis) -> None:
    result = await QueueFetchClient(redis, timeout_s=1).fetch(FetchRequest(url="https://shop.ua/p"))
    assert result.error == "no_fetch_worker"


GUARD_HOSTS = {"public.test": ["127.0.0.1"], "internal.test": ["10.0.0.1"]}


async def guard_resolver(host: str) -> list[str]:
    return GUARD_HOSTS.get(host, ["192.168.1.1"])


def allow_loopback_as_public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return address.is_global or str(address) == "127.0.0.1"


def guarded_fetcher() -> CurlCffiFetcher:
    return CurlCffiFetcher(policy=AddressPolicy(guard_resolver, allow_loopback_as_public))


async def test_public_only_request_is_pinned_to_the_validated_address(server: str) -> None:
    port = server.rsplit(":", 1)[1]
    result, _ = await guarded_fetcher().fetch(
        FetchRequest(url=f"http://public.test:{port}/product", public_only=True), DIRECT, None, 5
    )
    assert result.ok, result.error
    assert "RB38T600FSA" in result.body


async def test_public_only_redirect_is_validated_before_it_is_followed(server: str) -> None:
    port = server.rsplit(":", 1)[1]
    HITS.clear()
    followed, _ = await guarded_fetcher().fetch(
        FetchRequest(url=f"http://public.test:{port}/redirect-public", public_only=True), DIRECT, None, 5
    )
    assert followed.ok
    assert HITS == ["/redirect-public", "/product"]
    HITS.clear()
    blocked, _ = await guarded_fetcher().fetch(
        FetchRequest(url=f"http://public.test:{port}/redirect-internal", public_only=True), DIRECT, None, 5
    )
    assert blocked.error is not None
    assert blocked.error.startswith("unsafe_url")
    assert HITS == ["/redirect-internal"]


async def test_public_only_rejects_private_targets_without_connecting(server: str) -> None:
    HITS.clear()
    result, _ = await guarded_fetcher().fetch(
        FetchRequest(url="http://router.local/admin", public_only=True), DIRECT, None, 5
    )
    assert result.error is not None
    assert result.error.startswith("unsafe_url")
    assert HITS == []


@pytest.mark.skipif(not _chromium_installed(), reason="Patchright Chromium is not installed")
async def test_page_scripts_run_but_every_request_goes_through_the_address_check(server: str) -> None:
    port = server.rsplit(":", 1)[1]
    page = FetchResult(
        url=f"http://public.test:{port}/scripted",
        final_url=f"http://public.test:{port}/scripted",
        status=200,
        body="",
        level=1,
        fetched_at=datetime.now(UTC),
    )
    internal = page.model_copy(update={"final_url": f"http://internal.test:{port}/product"})
    browser = PatchrightFetcher(loader=guarded_fetcher())
    try:
        rendered, refused = await asyncio.gather(
            browser.render_guarded(page, DIRECT, 20), browser.render_guarded(internal, DIRECT, 20)
        )
    finally:
        await browser.close()
    assert rendered.ok, rendered.error
    assert "RB38T600FSA/UA" in rendered.body
    assert not refused.ok


class EndlessPage(CurlCffiFetcher):
    async def respond(self, *args: Any, **kwargs: Any) -> Any:
        content = b"<html><body><script>while (true) {}</script></body></html>"
        return SimpleNamespace(status_code=200, headers={"content-type": "text/html"}, content=content)


@pytest.mark.skipif(not _chromium_installed(), reason="Patchright Chromium is not installed")
async def test_the_guarded_browser_has_no_network_of_its_own(server: str) -> None:
    listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    listener.bind(("127.0.0.1", 0))
    listener.setblocking(False)
    fetcher = PatchrightFetcher()
    browser = await fetcher._launch_guarded()
    try:
        tab = await browser.new_page()
        with pytest.raises(Exception, match="ERR_PROXY_CONNECTION_FAILED"):
            await tab.goto(f"{server}/product")
        tab = await browser.new_page()
        await tab.evaluate(
            """async (port) => {
                const peer = new RTCPeerConnection({iceServers: [{urls: `stun:127.0.0.1:${port}`}]});
                peer.createDataChannel("x");
                await peer.setLocalDescription(await peer.createOffer());
                await new Promise((done) => setTimeout(done, 1500));
            }""",
            listener.getsockname()[1],
        )
        with pytest.raises(BlockingIOError):
            listener.recv(1)
    finally:
        listener.close()
        await browser.close()
        await fetcher.close()


@pytest.mark.skipif(not _chromium_installed(), reason="Patchright Chromium is not installed")
async def test_a_page_that_never_stops_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pds.fetch.levels.NETWORK_IDLE_MS", 1000)
    page = FetchResult(
        url="http://public.test/",
        final_url="http://public.test/",
        status=200,
        body="",
        level=1,
        fetched_at=datetime.now(UTC),
    )
    browser = PatchrightFetcher(loader=EndlessPage())
    launched: list[Any] = []
    launch = browser._launch_guarded

    async def remember() -> Any:
        launched.append(await launch())
        return launched[-1]

    monkeypatch.setattr(browser, "_launch_guarded", remember)
    started = time.monotonic()
    try:
        result = await browser.render_guarded(page, DIRECT, 1)
        assert not launched[0].is_connected()
    finally:
        await browser.close()
    assert not result.ok
    assert time.monotonic() - started < 15


@pytest.mark.skipif(not _chromium_installed(), reason="Patchright Chromium is not installed")
async def test_render_guarded_reuses_already_fetched_document_html(server: str) -> None:
    port = server.rsplit(":", 1)[1]
    seen_urls: list[str] = []

    class RecordingLoader(CurlCffiFetcher):
        async def respond(self, request: FetchRequest, *args: Any, **kwargs: Any) -> Any:
            seen_urls.append(request.url)
            return await super().respond(request, *args, **kwargs)

    loader = RecordingLoader(policy=AddressPolicy(guard_resolver, allow_loopback_as_public))
    first, _ = await loader.fetch(
        FetchRequest(url=f"http://public.test:{port}/scripted", public_only=True), DIRECT, None, 5
    )
    seen_urls.clear()
    browser = PatchrightFetcher(loader=loader)
    try:
        rendered = await browser.render_guarded(first, DIRECT, 20)
    finally:
        await browser.close()
    assert rendered.ok, rendered.error
    assert "RB38T600FSA/UA" in rendered.body
    assert first.final_url not in seen_urls


@pytest.mark.skipif(not _chromium_installed(), reason="Patchright Chromium is not installed")
@pytest.mark.parametrize("content_type", ["text/html", "text/html; charset=windows-1251"])
async def test_render_guarded_keeps_the_letters_of_a_windows_1251_page(content_type: str) -> None:
    page = FetchResult(
        url="http://public.test/",
        final_url="http://public.test/",
        status=200,
        body='<html><head><meta charset="windows-1251"><title>Чайник</title></head><body></body></html>',
        content_type=content_type,
        level=1,
        fetched_at=datetime.now(UTC),
    )
    browser = PatchrightFetcher()
    try:
        rendered = await browser.render_guarded(page, DIRECT, 20)
    finally:
        await browser.close()
    assert "<title>Чайник</title>" in rendered.body
