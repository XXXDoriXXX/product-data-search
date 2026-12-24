import asyncio
import json
import uuid
from datetime import UTC, datetime

from redis.asyncio import Redis
from redis.exceptions import RedisError

from pds.domain import FetchRequest, FetchResult
from pds.observability import get_logger

log = get_logger(__name__)

JOBS_KEY = "fetch:jobs"
REPLY_PREFIX = "fetch:reply:"
WORKER_HEARTBEAT_PREFIX = "fetch:worker:"
REPLY_TTL_S = 300
CANCEL_CHANNEL = "fetch:cancel"
WITHDRAW_TIMEOUT_S = 2


class QueueFetchClient:
    def __init__(self, redis: Redis, timeout_s: float = 180) -> None:
        self._redis = redis
        self._timeout_s = timeout_s

    async def workers_alive(self) -> int:
        count = 0
        async for _ in self._redis.scan_iter(match=f"{WORKER_HEARTBEAT_PREFIX}*"):
            count += 1
        return count

    async def fetch(self, request: FetchRequest) -> FetchResult:
        if await self.workers_alive() == 0:
            return failed_result(request, "no_fetch_worker")
        job_id = uuid.uuid4().hex
        reply_key = f"{REPLY_PREFIX}{job_id}"
        job = json.dumps({"id": job_id, "reply_to": reply_key, "request": request.model_dump()})
        try:
            await self._redis.lpush(JOBS_KEY, job)
            reply = await self._redis.blpop([reply_key], timeout=self._timeout_s)
        except asyncio.CancelledError:
            await self._withdraw(job_id, job)
            raise
        if reply is None:
            return failed_result(request, "fetch_worker_timeout")
        return FetchResult.model_validate_json(reply[1])

    async def _withdraw(self, job_id: str, job: str) -> None:
        try:
            async with asyncio.timeout(WITHDRAW_TIMEOUT_S):
                if not await self._redis.lrem(JOBS_KEY, 1, job):
                    await self._redis.publish(CANCEL_CHANNEL, job_id)
        except (RedisError, TimeoutError) as exc:
            log.warning("fetch_job_not_withdrawn", error=f"{type(exc).__name__}: {exc}")

    async def close(self) -> None:
        return None


def failed_result(request: FetchRequest, error: str) -> FetchResult:
    return FetchResult(
        url=request.url,
        final_url=request.url,
        status=0,
        body="",
        level=-1,
        fetched_at=datetime.now(UTC),
        error=error,
    )
