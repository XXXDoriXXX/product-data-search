import itertools
import secrets
import time

from picklens.config import Settings
from picklens.fetch.base import ProxyProvider, ProxySession


class DirectProxy:
    name = "direct"

    def session_for(self, domain: str) -> ProxySession:
        return ProxySession(session_id="direct", url=None)

    def mark_bad(self, session: ProxySession) -> None:
        return None


class StaticProxyPool:
    name = "static"

    def __init__(self, urls: list[str], cooldown_s: float = 600) -> None:
        if not urls:
            raise ValueError("static proxy pool needs at least one proxy url")
        self._urls = urls
        self._cycle = itertools.cycle(range(len(urls)))
        self._bad_until: dict[int, float] = {}
        self._sticky: dict[str, int] = {}
        self._cooldown_s = cooldown_s

    def session_for(self, domain: str) -> ProxySession:
        now = time.monotonic()
        index = self._sticky.get(domain)
        if index is None or self._bad_until.get(index, 0) > now:
            for _ in range(len(self._urls)):
                candidate = next(self._cycle)
                if self._bad_until.get(candidate, 0) <= now:
                    index = candidate
                    break
            else:
                index = next(self._cycle)
            self._sticky[domain] = index
        return ProxySession(session_id=f"static-{index}", url=self._urls[index])

    def mark_bad(self, session: ProxySession) -> None:
        index = int(session.session_id.rsplit("-", 1)[1])
        self._bad_until[index] = time.monotonic() + self._cooldown_s
        for domain, sticky in list(self._sticky.items()):
            if sticky == index:
                del self._sticky[domain]


class RotatingResidentialProxy:
    name = "rotating"

    def __init__(self, template: str, session_ttl_s: float = 900) -> None:
        if "{session}" not in template:
            raise ValueError("rotating proxy template must contain {session}")
        self._template = template
        self._ttl = session_ttl_s
        self._sessions: dict[str, tuple[str, float]] = {}

    def session_for(self, domain: str) -> ProxySession:
        now = time.monotonic()
        current = self._sessions.get(domain)
        if current is None or current[1] < now:
            current = (secrets.token_hex(6), now + self._ttl)
            self._sessions[domain] = current
        session_id = current[0]
        return ProxySession(session_id=f"rot-{session_id}", url=self._template.format(session=session_id))

    def mark_bad(self, session: ProxySession) -> None:
        for domain, (sid, _) in list(self._sessions.items()):
            if f"rot-{sid}" == session.session_id:
                del self._sessions[domain]


def build_proxy_provider(settings: Settings) -> ProxyProvider:
    if settings.proxy_mode == "static":
        return StaticProxyPool(settings.proxy_urls)
    if settings.proxy_mode == "rotating":
        if not settings.proxy_rotating_template:
            raise ValueError("PROXY_ROTATING_TEMPLATE is required for rotating proxies")
        return RotatingResidentialProxy(settings.proxy_rotating_template)
    return DirectProxy()
