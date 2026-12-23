import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from pds.config import Settings
from pds.domain import Intent, SearchHit, SourceType
from pds.identity.normalizer import ModelId, find_model_in_text
from pds.identity.rules import get_brand_catalog
from pds.observability import get_logger, record_cost
from pds.registry import domain_of
from pds.resolve.trust import TrustPriors
from pds.search.base import ProviderUnavailable, SearchProvider
from pds.search.budget import BudgetLedger, ProvidersConfig, SerpCacheStore
from pds.search.queries import build_queries
from pds.search.sitemap_crawler import slug_of
from pds.search.urls import canonical_url, dedupe_key
from pds.sites.site_search import SiteHits

log = get_logger(__name__)

STRONG_SOURCE_TYPES = frozenset({SourceType.MANUFACTURER, SourceType.TOP_RETAILER})
SKIPPED_EXTENSIONS = re.compile(r"\.(pdf|jpe?g|png|gif|webp|mp4|zip|docx?|xlsx?)(\?|$)", re.I)
SKIPPED_HOSTS = re.compile(
    r"(^|\.)(youtube\.com|youtu\.be|facebook\.com|instagram\.com|tiktok\.com|t\.me|twitter\.com|x\.com|"
    r"pinterest\.com|google\.[a-z.]+|wikipedia\.org)$",
    re.I,
)
MAX_PER_DOMAIN = 2
SERP_LIMIT = 10
WIDE_SERP_LIMIT = 30
CHANNEL_PRIORITY = {"feed": 0, "url_index": 1, "site_search": 2, "searxng": 3, "brave": 4, "serper": 5}


class SiteSearch(Protocol):
    async def search(self, model: ModelId, intent: Intent) -> SiteHits: ...


class CoreIndex(Protocol):
    name: str

    async def search_core(self, core: str, limit: int = 30) -> list[SearchHit]: ...


@dataclass
class Candidate:
    url: str
    domain: str
    channel: str
    title: str
    snippet: str
    source_type: SourceType
    trust: float
    valid: bool
    rank: int = 0
    payload: dict[str, Any] | None = None
    names_brand: bool = False


@dataclass
class DiscoveryResult:
    candidates: list[Candidate]
    channels_used: list[str] = field(default_factory=list)
    channels_skipped: dict[str, str] = field(default_factory=dict)
    failed_sites: dict[str, str] = field(default_factory=dict)

    @property
    def valid(self) -> list[Candidate]:
        return [c for c in self.candidates if c.valid]


class DiscoveryService:
    def __init__(
        self,
        settings: Settings,
        trust: TrustPriors,
        providers_config: ProvidersConfig,
        budget: BudgetLedger,
        cache: SerpCacheStore,
        url_index: CoreIndex | None,
        site_search: SiteSearch | None,
        serp_providers: Sequence[SearchProvider],
    ) -> None:
        self._settings = settings
        self._trust = trust
        self._config = providers_config
        self._budget = budget
        self._cache = cache
        self._url_index = url_index
        self._site_search = site_search
        self._serp = list(serp_providers)

    def _to_candidate(self, hit: SearchHit, model: ModelId, channel: str) -> Candidate | None:
        url = canonical_url(hit.url)
        if SKIPPED_EXTENSIONS.search(url):
            return None
        host = domain_of(url)
        if not host or SKIPPED_HOSTS.search(host):
            return None
        config = self._trust.registry.for_url(url)
        domain = config.domain if config else host
        if (
            config
            and config.path_prefix
            and not re.sub(r"^https?://[^/]+", "", url).startswith(config.path_prefix)
        ):
            return None
        slug_text = re.sub(r"[/_\-+.]+", " ", slug_of(url))
        valid = any(find_model_in_text(model, text) for text in (hit.title, slug_text, hit.snippet))
        names_brand = bool(model.brand) and get_brand_catalog().mentioned(
            model.brand or "", [hit.title, slug_text, hit.snippet]
        )
        return Candidate(
            url=url,
            domain=domain,
            channel=channel,
            title=hit.title,
            snippet=hit.snippet,
            source_type=self._trust.source_type(domain),
            trust=self._trust.prior(domain),
            valid=valid,
            rank=hit.rank,
            payload=hit.payload,
            names_brand=names_brand,
        )

    def _sufficient(self, candidates: dict[str, Candidate]) -> bool:
        valid = [c for c in candidates.values() if c.valid]
        return len(valid) >= self._settings.min_valid_sources and any(
            c.source_type in STRONG_SOURCE_TYPES for c in valid
        )

    def _merge(self, pool: dict[str, Candidate], hits: list[SearchHit], model: ModelId, channel: str) -> int:
        added = 0
        for hit in hits:
            candidate = self._to_candidate(hit, model, hit.provider if channel == "index" else channel)
            if candidate is None:
                continue
            key = dedupe_key(candidate.url)
            existing = pool.get(key)
            if existing is None:
                pool[key] = candidate
                added += 1
            elif candidate.valid and not existing.valid:
                existing.valid = True
                existing.title = candidate.title or existing.title
        return added

    async def _run_serp(
        self, provider: SearchProvider, queries: list[str], model: ModelId, limit: int
    ) -> list[SearchHit]:
        limits = self._config.limits(provider.name)
        hits: list[SearchHit] = []
        max_queries = limits.max_queries_per_request or len(queries)
        for query in queries[:max_queries]:
            if provider.cacheable:
                cached = await self._cache.get(provider.name, query)
                if cached is not None:
                    hits.extend(cached)
                    continue
            if not await self._budget.allows(provider.name, provider.cost_per_query_usd):
                raise ProviderUnavailable(f"{provider.name} monthly budget exhausted")
            try:
                found = await provider.search(query, limit=limit)
            except httpx.HTTPError as exc:
                log.warning("serp_query_failed", provider=provider.name, query=query, error=str(exc))
                continue
            await self._budget.record(provider.name, provider.cost_per_query_usd)
            record_cost(f"search:{provider.name}", provider.cost_per_query_usd)
            if provider.cacheable:
                await self._cache.put(provider.name, query, found)
            hits.extend(found)
        return hits

    async def discover(self, model: ModelId, intent: Intent) -> DiscoveryResult:
        pool: dict[str, Candidate] = {}
        result = DiscoveryResult(candidates=[])

        if self._url_index is not None and self._config.limits("url_index").enabled:
            self._merge(pool, await self._url_index.search_core(model.core), model, "index")
            result.channels_used.append("url_index")

        needs_fresh_offers = intent in (Intent.OFFERS, Intent.USED, Intent.ALL)
        if (
            self._site_search is not None
            and self._config.limits("site_search").enabled
            and (needs_fresh_offers or not self._sufficient(pool))
        ):
            try:
                hits, result.failed_sites = await asyncio.wait_for(
                    self._site_search.search(model, intent), timeout=90
                )
            except TimeoutError:
                hits = []
                result.channels_skipped["site_search"] = "timeout"
            self._merge(pool, hits, model, "site_search")
            result.channels_used.append("site_search")

        queries = build_queries(model, intent)
        for provider in self._serp:
            widens_offers = needs_fresh_offers and provider.cost_per_query_usd == 0
            if self._sufficient(pool) and not widens_offers:
                continue
            available = getattr(provider, "available", True)
            if not available or not self._config.limits(provider.name).enabled:
                result.channels_skipped[provider.name] = "not configured"
                continue
            try:
                limit = WIDE_SERP_LIMIT if widens_offers else SERP_LIMIT
                hits = await self._run_serp(provider, queries, model, limit)
            except ProviderUnavailable as exc:
                result.channels_skipped[provider.name] = str(exc)
                continue
            self._merge(pool, hits, model, provider.name)
            result.channels_used.append(provider.name)

        result.candidates = self._select(list(pool.values()), needs_fresh_offers)
        log.info(
            "discovery_done",
            model=model.full,
            candidates=len(result.candidates),
            valid=len(result.valid),
            channels=result.channels_used,
            failed_sites=result.failed_sites,
        )
        return result

    def _select(self, candidates: list[Candidate], wide: bool) -> list[Candidate]:
        limit = self._settings.max_offer_pages_per_request if wide else self._settings.max_pages_per_request
        ordered = sorted(
            candidates,
            key=lambda c: (
                not c.valid,
                not c.names_brand,
                -c.trust,
                CHANNEL_PRIORITY.get(c.channel, 9),
                c.rank,
            ),
        )
        per_domain: dict[str, int] = {}
        selected: list[Candidate] = []
        for candidate in ordered:
            if not candidate.valid:
                continue
            if per_domain.get(candidate.domain, 0) >= MAX_PER_DOMAIN:
                continue
            per_domain[candidate.domain] = per_domain.get(candidate.domain, 0) + 1
            selected.append(candidate)
            if len(selected) >= limit:
                break
        return selected
