import asyncio
import json
import time
from typing import Any

from redis.asyncio import Redis

from pds.fetch.base import HarvestedCookies

SLOWER_TTL_S = 24 * 3600
MAX_HALVINGS = 3
_TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local rate = tonumber(ARGV[1])
local burst = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local max_wait = tonumber(ARGV[4])
local state = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(state[1])
local ts = tonumber(state[2])
if tokens == nil then
  tokens = burst
  ts = now
end
tokens = math.min(burst, tokens + (now - ts) * rate)
tokens = tokens - 1
local wait = math.max(0, -tokens / rate)
if wait > max_wait then
  return '-1'
end
redis.call('HSET', key, 'tokens', tokens, 'ts', now)
redis.call('EXPIRE', key, math.ceil(burst / rate + wait) + 60)
return tostring(wait)
"""


class RedisRateLimiter:
    def __init__(self, redis: Redis, prefix: str = "ratelimit") -> None:
        self._redis = redis
        self._prefix = prefix
        self._script = redis.register_script(_TOKEN_BUCKET_LUA)

    async def reserve(self, key: str, rate_per_s: float, burst: int, max_wait_s: float = 60) -> float | None:
        result = await self._script(
            keys=[f"{self._prefix}:{key}"], args=[rate_per_s, max(burst, 1), time.time(), max_wait_s]
        )
        wait = float(result.decode() if isinstance(result, bytes) else result)
        return wait if wait >= 0 else None

    async def acquire(self, key: str, rate_per_s: float, burst: int, max_wait_s: float = 60) -> float:
        wait = await self.reserve(key, rate_per_s, burst, max_wait_s)
        if wait is None:
            raise TimeoutError(f"rate limit wait for {key} exceeds {max_wait_s}s")
        try:
            await asyncio.sleep(wait)
        except asyncio.CancelledError:
            await self._redis.hincrbyfloat(f"{self._prefix}:{key}", "tokens", 1)
            raise
        return wait


class CookieStore:
    def __init__(self, redis: Redis, default_ttl_s: int = 6 * 3600) -> None:
        self._redis = redis
        self._ttl = default_ttl_s

    @staticmethod
    def _key(domain: str, proxy_session_id: str) -> str:
        return f"cookies:{domain}:{proxy_session_id}"

    async def save(self, domain: str, harvested: HarvestedCookies, expires_at: float | None = None) -> None:
        ttl = self._ttl
        if expires_at:
            ttl = max(60, min(ttl, int(expires_at - time.time())))
        payload = json.dumps(
            {"cookies": harvested.cookies, "user_agent": harvested.user_agent, "headers": harvested.headers}
        )
        await self._redis.set(self._key(domain, harvested.proxy_session_id), payload, ex=ttl)

    async def load(self, domain: str, proxy_session_id: str) -> HarvestedCookies | None:
        raw = await self._redis.get(self._key(domain, proxy_session_id))
        if not raw:
            return None
        data: dict[str, Any] = json.loads(raw)
        return HarvestedCookies(
            cookies=data["cookies"],
            user_agent=data["user_agent"],
            proxy_session_id=proxy_session_id,
            headers=data.get("headers") or {},
        )

    async def invalidate(self, domain: str, proxy_session_id: str) -> None:
        await self._redis.delete(self._key(domain, proxy_session_id))


class FetchMetrics:
    def __init__(self, redis: Redis, level_memory_ttl_s: int = 24 * 3600) -> None:
        self._redis = redis
        self._level_ttl = level_memory_ttl_s

    async def record(self, domain: str, level: int, outcome: str, elapsed_ms: int) -> None:
        key = f"metrics:fetch:{domain}"
        pipe = self._redis.pipeline()
        pipe.hincrby(key, f"L{level}:{outcome}", 1)
        pipe.hincrby(key, f"L{level}:elapsed_ms", elapsed_ms)
        pipe.sadd("metrics:fetch:domains", domain)
        await pipe.execute()

    async def snapshot(self) -> dict[str, dict[str, dict[str, int]]]:
        domains = sorted(
            d.decode() if isinstance(d, bytes) else d
            for d in await self._redis.smembers("metrics:fetch:domains")
        )
        result: dict[str, dict[str, dict[str, int]]] = {}
        for domain in domains:
            raw = await self._redis.hgetall(f"metrics:fetch:{domain}")
            levels: dict[str, dict[str, int]] = {}
            for field, value in raw.items():
                name = field.decode() if isinstance(field, bytes) else field
                level, metric = name.split(":", 1)
                levels.setdefault(level, {})[metric] = int(value)
            result[domain] = levels
        return result

    async def remembered_level(self, domain: str) -> int | None:
        raw = await self._redis.get(f"fetch:level:{domain}")
        return int(raw) if raw is not None else None

    async def remember_level(self, domain: str, level: int) -> None:
        await self._redis.set(f"fetch:level:{domain}", level, ex=self._level_ttl)

    async def count_rescue(self, domain: str) -> int:
        key = f"fetch:rescues:{domain}"
        pipe = self._redis.pipeline()
        pipe.incr(key)
        pipe.expire(key, self._level_ttl)
        return int((await pipe.execute())[0])

    async def forget_rescues(self, domain: str) -> None:
        await self._redis.delete(f"fetch:rescues:{domain}")

    async def mark_blocked(self, domain: str, seconds: int) -> None:
        await self._redis.set(f"fetch:blocked:{domain}", "1", ex=seconds)

    async def mark_too_fast(self, domain: str) -> None:
        pipe = self._redis.pipeline()
        pipe.incr(f"fetch:slower:{domain}")
        pipe.expire(f"fetch:slower:{domain}", SLOWER_TTL_S)
        await pipe.execute()

    async def allowed_share(self, domain: str) -> float:
        halvings = int(await self._redis.get(f"fetch:slower:{domain}") or 0)
        return 0.5 ** min(halvings, MAX_HALVINGS)

    async def is_blocked(self, domain: str) -> bool:
        return bool(await self._redis.exists(f"fetch:blocked:{domain}"))
