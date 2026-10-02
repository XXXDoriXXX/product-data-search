from typing import Protocol

from picklens.domain import SearchHit


class SearchProvider(Protocol):
    name: str
    cost_per_query_usd: float
    cacheable: bool

    async def search(self, query: str, limit: int = 10) -> list[SearchHit]: ...


class ProviderUnavailable(Exception):
    pass
