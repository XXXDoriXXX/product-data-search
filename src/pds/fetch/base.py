from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from pds.domain import FetchRequest, FetchResult

MISSING_STATUSES = frozenset({404, 410})


@dataclass(frozen=True)
class ProxySession:
    session_id: str
    url: str | None = None


@dataclass
class HarvestedCookies:
    cookies: dict[str, str]
    user_agent: str
    proxy_session_id: str
    headers: dict[str, str] = field(default_factory=dict)


class ProxyProvider(Protocol):
    name: str

    def session_for(self, domain: str) -> ProxySession: ...

    def mark_bad(self, session: ProxySession) -> None: ...


class LevelFetcher(Protocol):
    level: int
    name: str

    async def fetch(
        self,
        request: FetchRequest,
        proxy: ProxySession,
        cookies: HarvestedCookies | None,
        timeout_s: float,
    ) -> tuple[FetchResult, HarvestedCookies | None]: ...


@runtime_checkable
class ScriptRenderer(Protocol):
    async def render_guarded(
        self, page: FetchResult, proxy: ProxySession, timeout_s: float
    ) -> FetchResult: ...


class FetchClient(Protocol):
    async def fetch(self, request: FetchRequest) -> FetchResult: ...

    async def close(self) -> None: ...


def failure_reason(result: FetchResult) -> str | None:
    if result.ok or (result.error is None and not result.blocked and result.status in MISSING_STATUSES):
        return None
    if result.blocked:
        return "blocked"
    return result.error.split(":")[0] if result.error else f"http_{result.status}"


class FailureNotingFetch:
    def __init__(self, inner: FetchClient) -> None:
        self._inner = inner
        self.failure: str | None = None

    async def fetch(self, request: FetchRequest) -> FetchResult:
        result = await self._inner.fetch(request)
        self.failure = failure_reason(result) or self.failure
        return result

    async def close(self) -> None:
        return None
