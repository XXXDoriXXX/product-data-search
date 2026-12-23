import asyncio
from typing import NamedTuple

from pds.domain import Intent, SearchHit, SourceType
from pds.fetch.base import FailureNotingFetch, FetchClient
from pds.identity.normalizer import ModelId
from pds.observability import get_logger
from pds.registry import DomainRegistry
from pds.sites.base import SiteAdapter
from pds.sites.registry import AdapterRegistry

log = get_logger(__name__)
PER_SITE_TIMEOUT_S = 60


class SiteHits(NamedTuple):
    hits: list[SearchHit]
    failures: dict[str, str]


class SiteSearchService:
    def __init__(
        self, adapters: AdapterRegistry, domains: DomainRegistry, fetch: FetchClient, concurrency: int = 4
    ) -> None:
        self._adapters = adapters
        self._domains = domains
        self._fetch = fetch
        self._semaphore = asyncio.Semaphore(concurrency)

    def select(self, model: ModelId, intent: Intent) -> list[SiteAdapter]:
        selected: list[SiteAdapter] = []
        for adapter in self._adapters.all():
            if intent not in adapter.searchable_for and Intent.ALL not in adapter.searchable_for:
                continue
            config = self._domains.get(adapter.domain)
            if config is None or not config.site_search:
                continue
            if (
                config.source_type == SourceType.MANUFACTURER
                and (config.brand or "").lower() != (model.brand or "").lower()
            ):
                continue
            if config.source_type == SourceType.CLASSIFIEDS and intent not in (Intent.USED, Intent.OFFERS):
                continue
            selected.append(adapter)
        return selected

    async def _one(
        self, adapter: SiteAdapter, model: ModelId, intent: Intent
    ) -> tuple[list[SearchHit], str | None]:
        async with self._semaphore:
            fetch = FailureNotingFetch(self._fetch)
            try:
                hits = await asyncio.wait_for(adapter.search(model, intent, fetch), PER_SITE_TIMEOUT_S)
            except Exception as exc:
                log.warning("site_search_failed", domain=adapter.domain, error=f"{type(exc).__name__}: {exc}")
                return [], type(exc).__name__
            return hits, None if hits else fetch.failure

    async def search(self, model: ModelId, intent: Intent) -> SiteHits:
        adapters = self.select(model, intent)
        results = await asyncio.gather(*(self._one(a, model, intent) for a in adapters))
        failures = {
            a.domain: failure
            for a, (_, failure) in zip(adapters, results, strict=True)
            if failure is not None
        }
        return SiteHits([hit for hits, _ in results for hit in hits], failures)
