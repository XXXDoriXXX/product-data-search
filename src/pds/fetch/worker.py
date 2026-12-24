import asyncio
import json
import signal
import socket
from functools import partial
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import RedisError

from pds.config import get_settings
from pds.domain import FetchRequest, FetchResult
from pds.fetch.base import FetchClient
from pds.fetch.factory import build_cascade
from pds.fetch.queue import CANCEL_CHANNEL, JOBS_KEY, REPLY_TTL_S, WORKER_HEARTBEAT_PREFIX, failed_result
from pds.observability import configure_logging, get_logger
from pds.redis_client import connect
from pds.registry import get_domain_registry

log = get_logger(__name__)
HEARTBEAT_TTL_S = 30
JOBS_PER_FETCH_SLOT = 8
CANCEL_RETRY_S = 2


class FetchWorker:
    def __init__(self, redis: Redis, client: FetchClient, concurrency: int, name: str | None = None) -> None:
        self._redis = redis
        self._client = client
        self._semaphore = asyncio.Semaphore(concurrency)
        self._name = name or socket.gethostname()
        self._stopping = asyncio.Event()
        self._tasks: dict[str, asyncio.Task[None]] = {}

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

    async def _watch_cancellations(self) -> None:
        while True:
            try:
                async with self._redis.pubsub(ignore_subscribe_messages=True) as channel:
                    await channel.subscribe(CANCEL_CHANNEL)
                    async for message in channel.listen():
                        task = self._tasks.get(message["data"].decode())
                        if task is not None:
                            task.cancel()
            except RedisError as exc:
                log.warning("fetch_cancellations_lost", error=f"{type(exc).__name__}: {exc}")
                await asyncio.sleep(CANCEL_RETRY_S)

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

    def _forget(self, job_id: str, _: asyncio.Task[None]) -> None:
        self._tasks.pop(job_id, None)

    async def _run_job(self, raw: bytes | str) -> None:
        async with self._semaphore:
            await self.handle(raw)

    async def run(self) -> None:
        heartbeat = asyncio.create_task(self._heartbeat())
        cancellations = asyncio.create_task(self._watch_cancellations())
        log.info("fetch_worker_started", name=self._name)
        while not self._stopping.is_set():
            await self._semaphore.acquire()
            self._semaphore.release()
            item = await self._redis.brpop([JOBS_KEY], timeout=2)
            if item is None:
                continue
            job_id = str(json.loads(item[1])["id"])
            task = asyncio.create_task(self._run_job(item[1]))
            self._tasks[job_id] = task
            task.add_done_callback(partial(self._forget, job_id))
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        cancellations.cancel()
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
        (settings.fetch_concurrency + settings.http_concurrency) * JOBS_PER_FETCH_SLOT,
    )
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, worker.stop)
    await worker.run()
    await redis.aclose()


def run() -> None:
    asyncio.run(main())
