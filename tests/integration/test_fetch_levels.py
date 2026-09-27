import asyncio
import json
import shutil
from collections.abc import Iterator
from pathlib import Path

import fakeredis
import pytest
from tests.local_server import local_server

from pds.domain import FetchRequest
from pds.fetch.base import HarvestedCookies, ProxySession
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
