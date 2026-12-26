from typing import NamedTuple, Protocol

from pds.domain import SearchHit


class Locale(NamedTuple):
    country: str
    language: str

    @property
    def tag(self) -> str:
        return f"{self.language.lower()}-{self.country.upper()}"


UKRAINE = Locale("UA", "uk")


class SearchProvider(Protocol):
    name: str
    cost_per_query_usd: float
    cacheable: bool

    async def search(self, query: str, limit: int = 10) -> list[SearchHit]: ...


class LocalSearchProvider(Protocol):
    name: str
    cost_per_query_usd: float

    @property
    def available(self) -> bool: ...

    async def search(self, query: str, limit: int = 10, locale: Locale = UKRAINE) -> list[SearchHit]: ...


class ProviderUnavailable(Exception):
    pass
