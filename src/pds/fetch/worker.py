import asyncio
import json
import signal
import socket
from typing import Any

from redis.asyncio import Redis

from pds.config import get_settings
from pds.domain import FetchRequest, FetchResult
from pds.fetch.base import FetchClient
from pds.fetch.factory import build_cascade
from pds.fetch.queue import JOBS_KEY, REPLY_TTL_S, WORKER_HEARTBEAT_PREFIX, failed_result
from pds.observability import configure_logging, get_logger
from pds.redis_client import connect
from pds.registry import get_domain_registry

log = get_logger(__name__)
HEARTBEAT_TTL_S = 30
JOBS_PER_FETCH_SLOT = 8


class FetchWorker:
    def __init__(self, redis: Redis, client: FetchClient, concurrency: int, name: str | None = None) -> None:
        self._redis = redis
        self._client = client
        self._semaphore = asyncio.Semaphore(concurrency)
        self._name = name or socket.gethostname()
        self._stopping = asyncio.Event()
        self._tasks: set[asyncio.Task[None]] = set()

    def stop(self) -> None:
        self._stopping.set()

    async def _heartbeat(self) -> None:
        while not self._stopping.is_set():
            await self._redis.set(f"{WORKER_HEARTBEAT_PREFIX}{self._name}", "1", ex=HEARTBEAT_TTL_S)
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=HEARTBEAT_TTL_S / 3)
            except TimeoutError:
                continue
        await self._redis.delete(f"{WORKER_HEARTBEAT_PREFIX}{self._name}")

    async def handle(self, raw: bytes | str) -> None:
        job: dict[str, Any] = json.loads(raw)
        request = FetchRequest.model_validate(job["request"])
        try:
            result: FetchResult = await self._client.fetch(request)
        except Exception as exc:
            log.exception("fetch_job_failed", url=request.url)
            result = failed_result(request, f"worker_error: {type(exc).__name__}: {exc}")
        await self._redis.lpush(job["reply_to"], result.model_dump_json())
        await self._redis.expire(job["reply_to"], REPLY_TTL_S)

    async def _run_job(self, raw: bytes | str) -> None:
        async with self._semaphore:
            await self.handle(raw)

    async def run(self) -> None:
        heartbeat = asyncio.create_task(self._heartbeat())
        log.info("fetch_worker_started", name=self._name)
        while not self._stopping.is_set():
            await self._semaphore.acquire()
            self._semaphore.release()
            item = await self._redis.brpop([JOBS_KEY], timeout=2)
            if item is None:
                continue
            task = asyncio.create_task(self._run_job(item[1]))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        await heartbeat
        await self._client.close()
        log.info("fetch_worker_stopped", name=self._name)


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    redis = connect(settings.redis_url)
    worker = FetchWorker(
        redis,
        build_cascade(settings, redis, get_domain_registry()),
        settings.fetch_concurrency * JOBS_PER_FETCH_SLOT,
    )
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, worker.stop)
    await worker.run()
    await redis.aclose()


def run() -> None:
    asyncio.run(main())
