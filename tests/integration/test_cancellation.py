import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import fakeredis
import httpx
import pytest
from fastapi import FastAPI, Request
from tests.integration.test_fetch_levels import guarded_fetcher
from tests.local_server import local_server

from pds.api.disconnect import ClientGone, while_connected
from pds.domain import FetchRequest, FetchResult
from pds.fetch.base import ProxySession
from pds.fetch.levels import CurlCffiFetcher, PatchrightFetcher
from pds.fetch.queue import JOBS_KEY, QueueFetchClient
from pds.fetch.state import RedisRateLimiter
from pds.fetch.worker import FetchWorker


class HangingFetch:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def fetch(self, request: FetchRequest) -> FetchResult:
        self.started.set()
        try:
            await asyncio.sleep(60)
        finally:
            self.cancelled.set()
        raise AssertionError

    async def close(self) -> None:
        return None


async def test_abandoning_a_fetch_stops_it_in_the_worker() -> None:
    redis = fakeredis.FakeAsyncRedis()
    backend = HangingFetch()
    worker = FetchWorker(redis, backend, concurrency=1, name="w")
    running = asyncio.create_task(worker.run())
    await asyncio.sleep(0.1)
    fetch = asyncio.create_task(
        QueueFetchClient(redis, timeout_s=30).fetch(FetchRequest(url="https://shop.ua/p"))
    )
    await asyncio.wait_for(backend.started.wait(), 5)
    fetch.cancel()
    await asyncio.wait_for(backend.cancelled.wait(), 5)
    worker.stop()
    await asyncio.wait_for(running, 10)


async def test_abandoning_a_waiting_fetch_removes_it_from_the_queue() -> None:
    redis = fakeredis.FakeAsyncRedis()
    await redis.set("fetch:worker:busy", "1")
    fetch = asyncio.create_task(
        QueueFetchClient(redis, timeout_s=30).fetch(FetchRequest(url="https://shop.ua/p"))
    )
    await asyncio.sleep(0.1)
    assert await redis.llen(JOBS_KEY) == 1
    fetch.cancel()
    with pytest.raises(asyncio.CancelledError):
        await fetch
    assert await redis.llen(JOBS_KEY) == 0


async def test_an_abandoned_wait_gives_its_place_back() -> None:
    limiter = RedisRateLimiter(fakeredis.FakeAsyncRedis())
    await limiter.acquire("shop.ua", 0.1, 1)
    waiting = asyncio.create_task(limiter.acquire("shop.ua", 0.1, 1))
    await asyncio.sleep(0.05)
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    wait = await limiter.reserve("shop.ua", 0.1, 1)
    assert wait is not None
    assert wait < 11


async def test_work_stops_when_the_client_disconnects_and_finishes_when_it_stays() -> None:
    backend = HangingFetch()
    request = Request({"type": "http"}, receive=_disconnect_after(backend.started))
    with pytest.raises(ClientGone):
        await while_connected(request, backend.fetch(FetchRequest(url="https://shop.ua")))
    assert backend.cancelled.is_set()

    app = FastAPI()

    @app.get("/quick")
    async def quick(request: Request) -> str:
        return await while_connected(request, asyncio.sleep(0.01, "done"))

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        assert (await client.get("/quick")).json() == "done"


def _disconnect_after(event: asyncio.Event) -> Callable[[], Awaitable[dict[str, str]]]:
    async def receive() -> dict[str, str]:
        await event.wait()
        return {"type": "http.disconnect"}

    return receive


async def test_cookies_set_by_a_redirect_reach_the_next_address() -> None:
    with local_server() as server:
        port = server.rsplit(":", 1)[1]
        result, _ = await guarded_fetcher().fetch(
            FetchRequest(url=f"http://public.test:{port}/language", public_only=True),
            ProxySession("direct"),
            None,
            5,
        )
    assert result.ok, result.error


async def test_pictures_are_not_returned_as_text() -> None:
    with local_server() as server:
        result, _ = await CurlCffiFetcher().fetch(
            FetchRequest(url=f"{server}/photo.png"), ProxySession("direct"), None, 5
        )
    assert result.error == "not_a_text_page"
    assert result.body == ""


class SlowBrowser:
    def __init__(self) -> None:
        self.closed = False

    async def close(self) -> None:
        self.closed = True


async def test_cancelling_while_the_browser_starts_still_closes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetcher, browser, starting = PatchrightFetcher(), SlowBrowser(), asyncio.Event()

    async def launch() -> Any:
        starting.set()
        await asyncio.sleep(0.1)
        return browser

    monkeypatch.setattr(fetcher, "_launch_guarded", launch)
    page = FetchResult(
        url="https://shop.ua",
        final_url="https://shop.ua",
        status=200,
        body="",
        level=1,
        fetched_at=datetime.now(UTC),
    )
    render = asyncio.create_task(fetcher.render_guarded(page, ProxySession("direct"), 5))
    await starting.wait()
    render.cancel()
    with pytest.raises(asyncio.CancelledError):
        await render
    assert browser.closed
