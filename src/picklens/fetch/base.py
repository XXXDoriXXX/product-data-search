from dataclasses import dataclass, field
from typing import Protocol

from picklens.domain import FetchRequest, FetchResult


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


class FetchClient(Protocol):
    async def fetch(self, request: FetchRequest) -> FetchResult: ...

    async def close(self) -> None: ...
