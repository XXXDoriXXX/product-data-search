import asyncio
import socket
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from redis.asyncio import Redis

from pds.places.models import Place

CHECK_WITHIN_S = 0.7
REMEMBER_S = 7 * 24 * 3600
AT_ONCE = 16
NO_SUCH_HOST = frozenset({socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)})


def _host(url: str) -> str | None:
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


def _exists(host: str) -> bool:
    try:
        socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        if exc.errno in NO_SUCH_HOST:
            return False
        raise
    return True


class Sites:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis
        self._threads = ThreadPoolExecutor(AT_ONCE, thread_name_prefix="sites")
        self._running: set[asyncio.Task[bool]] = set()

    async def _is_gone(self, host: str) -> bool:
        key = f"site:exists:{host}"
        known = await self._redis.get(key)
        if known is not None:
            return int(known) == 0
        try:
            exists = await asyncio.get_running_loop().run_in_executor(self._threads, _exists, host)
        except (OSError, UnicodeError):
            return False
        await self._redis.set(key, int(exists), ex=REMEMBER_S)
        return not exists

    async def dead(self, urls: Iterable[str]) -> set[str]:
        by_host: dict[str, set[str]] = {}
        for url in urls:
            if host := _host(url):
                by_host.setdefault(host, set()).add(url)
        checks = {asyncio.create_task(self._is_gone(host)): host for host in by_host}
        if not checks:
            return set()
        self._running.update(checks)
        for check in checks:
            check.add_done_callback(self._running.discard)
        done, _ = await asyncio.wait(checks, timeout=CHECK_WITHIN_S)
        return {url for check in done if check.result() for url in by_host[checks[check]]}

    async def without_dead(self, places: Sequence[Place]) -> list[Place]:
        dead = await self.dead(place.website for place in places if place.website)
        return [
            place.model_copy(update={"website": None}) if place.website in dead else place for place in places
        ]
