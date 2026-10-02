import asyncio
import hashlib
import math
import re
import time
from collections.abc import Sequence
from decimal import Decimal

import httpx
from pydantic import BaseModel, Field
from redis.asyncio import Redis

from pds.domain import Availability, FetchRequest, FetchResult, Listing, PriceKind, SearchHit
from pds.extract.structured import parse_html, product_listings
from pds.fetch.base import FetchClient
from pds.observability import get_logger, record_cost, request_scope
from pds.registry import DomainRegistry, domain_of
from pds.search.base import ProviderUnavailable, SearchProvider
from pds.search.budget import BudgetLedger
from pds.search.discovery import SKIPPED_EXTENSIONS, SKIPPED_HOSTS
from pds.search.urls import canonical_url
from pds.service.cards import ProductCard, group_listings
from pds.sites.registry import AdapterRegistry

log = get_logger(__name__)

CACHE_TTL_S = 1800
PER_SITE_TIMEOUT_S = 45
PER_SITE_LIMIT = 40
WEB_MAX_PAGES = 10
MIN_WORD_LENGTH = 3
MIN_STEM_LENGTH = 4
MATCH_SHARE = 0.6
_WORD_RE = re.compile(r"[0-9a-zа-яіїєґ]+", re.I)
UNVERIFIED_NOTE = (
    "Keyword search without a model code: listings are matched by words in the title only, the service does "
    "not verify that they are the same product and does not store them as facts."
)


class ListingsQuery(BaseModel):
    query: str = Field(min_length=2, description="Free-text product description, e.g. 'крісло офісне'")
    used: bool = Field(default=False, description="Only second-hand listings")
    city: str | None = Field(default=None, description="City to prefer, e.g. 'Київ'")
    limit: int = Field(default=80, ge=1, le=200)
    min_price: Decimal | None = Field(default=None, ge=0, description="Lowest price for one item, UAH")
    max_price: Decimal | None = Field(default=None, ge=0, description="Highest price for one item, UAH")


class ListingsAnswer(BaseModel):
    query: ListingsQuery
    verified: bool = False
    note: str = UNVERIFIED_NOTE
    products: list[ProductCard] = Field(default_factory=list)
    listings: list[Listing]
    sites: dict[str, int]
    errors: dict[str, str] = Field(default_factory=dict)
    web_pages_checked: int = 0
    served_from_cache: bool
    total_cost_usd: float
    trace_id: str


def stem(word: str) -> str:
    word = word.lower()
    return word if len(word) <= MIN_STEM_LENGTH else word[: max(MIN_STEM_LENGTH, len(word) - 2)]


def query_stems(text: str) -> list[str]:
    return [stem(w) for w in _WORD_RE.findall(text) if len(w) >= MIN_WORD_LENGTH]


def is_relevant(stems: list[str], title: str) -> bool:
    if not stems:
        return False
    lowered = title.lower()
    matched = sum(1 for stem in stems if stem in lowered)
    return matched >= math.ceil(len(stems) * MATCH_SHARE)


def price_matches(query: ListingsQuery, item: Listing) -> bool:
    if query.min_price is None and query.max_price is None:
        return True
    if item.price is None or item.price_kind == PriceKind.WHOLESALE:
        return False
    if query.min_price is not None and item.price < query.min_price:
        return False
    return query.max_price is None or item.price <= query.max_price


async def _no_web() -> tuple[list[Listing], int]:
    return [], 0


def _sort_key(listing: Listing) -> tuple[bool, Decimal]:
    return (
        listing.availability == Availability.OUT_OF_STOCK,
        listing.price if listing.price is not None else Decimal("Infinity"),
    )


class CostRecordingFetch:
    def __init__(self, inner: FetchClient) -> None:
        self._inner = inner

    async def fetch(self, request: FetchRequest) -> FetchResult:
        result = await self._inner.fetch(request)
        record_cost(f"fetch:{domain_of(request.url)}", result.cost_usd)
        return result

    async def close(self) -> None:
        return None


class WebListings:
    def __init__(
        self,
        providers: Sequence[SearchProvider],
        budget: BudgetLedger,
        fetch: FetchClient,
        skip_domains: set[str],
        max_pages: int = WEB_MAX_PAGES,
    ) -> None:
        self._providers = list(providers)
        self._budget = budget
        self._fetch = fetch
        self._skip = skip_domains
        self._max_pages = max_pages

    async def _hits(self, text: str) -> list[SearchHit]:
        for provider in self._providers:
            if not getattr(provider, "available", True):
                continue
            if not await self._budget.allows(provider.name, provider.cost_per_query_usd):
                continue
            try:
                hits = await provider.search(f"{text} купити", limit=30)
            except (ProviderUnavailable, httpx.HTTPError, ValueError) as exc:
                log.info("web_listings_provider_failed", provider=provider.name, error=str(exc))
                continue
            await self._budget.record(provider.name, provider.cost_per_query_usd)
            record_cost(f"search:{provider.name}", provider.cost_per_query_usd)
            if hits:
                return hits
        return []

    def _pages(self, hits: list[SearchHit]) -> list[str]:
        urls: list[str] = []
        seen: set[str] = set()
        for hit in hits:
            url = canonical_url(hit.url)
            domain = domain_of(url)
            if not domain or SKIPPED_HOSTS.search(domain) or SKIPPED_EXTENSIONS.search(url):
                continue
            if any(domain == d or domain.endswith("." + d) for d in self._skip):
                continue
            if url in seen:
                continue
            seen.add(url)
            urls.append(url)
        return urls[: self._max_pages]

    async def _page(self, url: str) -> list[Listing]:
        page = await self._fetch.fetch(FetchRequest(url=url, max_level=2, public_only=True))
        tree = parse_html(page.body) if page.ok else None
        if tree is None:
            return []
        domain = domain_of(page.final_url or url)
        listings = []
        for item in product_listings(tree, page.final_url or url):
            offer = item.offer
            listings.append(
                Listing(
                    title=item.name,
                    url=item.url,
                    domain=domain,
                    shop=(offer.shop if offer and offer.shop else domain),
                    price=offer.price if offer else None,
                    currency=offer.currency if offer else "UAH",
                    rating=item.rating,
                    rating_count=item.rating_count,
                    availability=offer.availability if offer else Availability.UNKNOWN,
                    condition=offer.condition if offer else "new",
                    details=item.brand,
                )
            )
        return listings

    async def search(self, text: str) -> tuple[list[Listing], int]:
        urls = self._pages(await self._hits(text))
        results = await asyncio.gather(
            *(asyncio.wait_for(self._page(url), PER_SITE_TIMEOUT_S) for url in urls), return_exceptions=True
        )
        listings = [item for result in results if isinstance(result, list) for item in result]
        return listings, len(urls)


class ListingSearchService:
    def __init__(
        self,
        adapters: AdapterRegistry,
        domains: DomainRegistry,
        fetch: FetchClient,
        redis: Redis,
        web: WebListings | None = None,
    ) -> None:
        self._adapters = adapters
        self._domains = domains
        self._fetch = CostRecordingFetch(fetch)
        self._redis = redis
        self._web = web

    def keyword_domains(self) -> set[str]:
        return set(self._sites())

    def _sites(self) -> list[str]:
        sites = []
        for adapter in self._adapters.all():
            config = self._domains.get(adapter.domain)
            if adapter.supports_keywords and config is not None and config.site_search:
                sites.append(adapter.domain)
        return sites

    async def _one(self, domain: str, text: str) -> tuple[str, list[Listing], str | None]:
        adapter = self._adapters.for_domain(domain)
        if adapter is None:
            return domain, [], "no adapter"
        try:
            found = await asyncio.wait_for(
                adapter.keyword_search(text, self._fetch, PER_SITE_LIMIT), PER_SITE_TIMEOUT_S
            )
        except TimeoutError:
            return domain, [], "timeout"
        except Exception as exc:
            log.warning("keyword_search_failed", domain=domain, error=f"{type(exc).__name__}: {exc}")
            return domain, [], type(exc).__name__
        return domain, found, None

    async def search(self, query: ListingsQuery) -> ListingsAnswer:
        with request_scope() as (trace_id, ledger):
            key = "listings:" + hashlib.sha256(query.model_dump_json().encode("utf-8")).hexdigest()
            cached = await self._redis.get(key)
            if cached is not None:
                answer = ListingsAnswer.model_validate_json(cached)
                return answer.model_copy(
                    update={"served_from_cache": True, "total_cost_usd": 0.0, "trace_id": trace_id}
                )
            started = time.monotonic()
            stems = query_stems(query.query)
            site_task = asyncio.gather(*(self._one(domain, query.query) for domain in self._sites()))
            web_task = self._web.search(query.query) if self._web is not None else _no_web()
            results, (web_found, web_pages) = await asyncio.gather(site_task, web_task)
            results = [*results, ("web", web_found, None)] if self._web is not None else list(results)
            listings: list[Listing] = []
            sites: dict[str, int] = {}
            errors: dict[str, str] = {}
            for domain, found, error in results:
                if error:
                    errors[domain] = error
                kept = [
                    item
                    for item in found
                    if is_relevant(stems, item.title)
                    and (not query.used or item.condition == "used")
                    and (not query.city or not item.city or query.city.lower() in item.city.lower())
                    and price_matches(query, item)
                ]
                sites[domain] = len(kept)
                listings.extend(kept)
            listings.sort(key=_sort_key)
            products, rest = group_listings(listings[: query.limit])
            answer = ListingsAnswer(
                query=query,
                products=products,
                listings=sorted(rest, key=_sort_key),
                web_pages_checked=web_pages,
                sites=sites,
                errors=errors,
                served_from_cache=False,
                total_cost_usd=float(ledger.total),
                trace_id=trace_id,
            )
            await self._redis.set(key, answer.model_dump_json(), ex=CACHE_TTL_S)
            log.info(
                "listings_search_done",
                query=query.query,
                listings=len(answer.listings),
                products=len(answer.products),
                sites=sites,
                latency_ms=int((time.monotonic() - started) * 1000),
            )
            return answer
