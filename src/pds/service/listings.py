import asyncio
import hashlib
import itertools
import math
import re
import time
from collections.abc import Sequence
from decimal import Decimal
from typing import NamedTuple

import httpx
from pydantic import BaseModel, Field, field_validator
from redis.asyncio import Redis

from pds.domain import Availability, FetchRequest, FetchResult, Listing, PriceKind, SearchHit
from pds.fetch.base import FailureNotingFetch, FetchClient
from pds.observability import get_logger, record_cost, request_scope
from pds.registry import DomainRegistry, domain_of
from pds.search.base import ProviderUnavailable, SearchProvider
from pds.search.budget import BudgetLedger
from pds.search.discovery import SKIPPED_EXTENSIONS, SKIPPED_HOSTS
from pds.search.urls import canonical_url
from pds.service.cards import ProductCard, group_listings
from pds.service.shops import ShopResult, ShopSearch, page_listings
from pds.sites.base import SiteAdapter
from pds.sites.registry import AdapterRegistry

log = get_logger(__name__)

CACHE_TTL_S = 1800
INCOMPLETE_CACHE_TTL_S = 120
PER_SITE_TIMEOUT_S = 45
SMALL_SHOPS_SHARE = 4
PER_SITE_LIMIT = 40
WEB_MAX_PAGES = 10
MIN_WORD_LENGTH = 3
MIN_STEM_LENGTH = 4
MATCH_SHARE = 0.5
SPARSE_SITE_RESULTS = 10
MAX_ALTERNATIVES = 10
ALTERNATIVE_LIMIT = 15
SITE_BUDGET_S = 60.0
USED_GOODS_SITES = frozenset({"olx.ua", "prom.ua"})
MAX_REQUIRED_TERMS = 2
NEGATIONS = frozenset({"без", "крім", "окрім"})
SIDE_ITEM_WEIGHT = 0.3
ACCESSORY_PREPOSITIONS = frozenset({"для", "до", "на", "під"})
NOT_THE_PRODUCT_RE = re.compile(
    r"не\s*працю|не\s*робоч|несправн|під\s*ремонт|под\s*ремонт|на\s*запчаст|запчастин|на\s*розбір|"
    r"розбірка|for\s*parts",
    re.I,
)
BROAD_QUERY_WORDS = 2
DETAIL_WEIGHT = 0.5
MIN_SKELETON_LENGTH = 3
ADJECTIVE_ENDINGS = (
    "ий",
    "ій",
    "ая",
    "яя",
    "ое",
    "ее",
    "е",
    "є",
    "ова",
    "ева",
    "ьова",
    "льна",
    "чна",
    "зна",
    "дна",
    "ська",
    "цька",
    "зька",
    "ні",
    "ові",
)
_WORD_RE = re.compile(r"[0-9a-zа-яіїєґ]+", re.I)
_VOWELS_RE = re.compile(r"[аеєиіїоуюяaeiouy'’ʼ]")
UNVERIFIED_NOTE = (
    "Keyword search without a model code: listings come from each shop's own search and are ranked by "
    "`relevance` (share of your words found in the title, half weight when found only in `details`); the "
    "service does not verify that they are the same product and does not store them as facts. "
    "For a promising model, call find_offers with its brand and model to see every shop that sells it, "
    "including small ones, and fetch_page to read its specs and reviews."
)


class ListingsQuery(BaseModel):
    query: str = Field(min_length=2, description="Free-text product description, e.g. 'крісло офісне'")
    used: bool = Field(default=False, description="Only second-hand listings")
    city: str | None = Field(default=None, description="City to prefer, e.g. 'Київ'")
    limit: int = Field(default=80, ge=1, le=200)
    min_price: Decimal | None = Field(default=None, ge=0, description="Lowest price for one item, UAH")
    max_price: Decimal | None = Field(default=None, ge=0, description="Highest price for one item, UAH")
    alternatives: list[str] = Field(
        default_factory=list,
        description="More wordings searched together with the query: synonyms, one brand per entry",
    )
    more_shops: bool = Field(default=False, description="Also ask over a hundred smaller shops, up to 15 s")

    @field_validator("alternatives")
    @classmethod
    def keep_first_alternatives(cls, value: list[str]) -> list[str]:
        return value[:MAX_ALTERNATIVES]


class ListingsAnswer(BaseModel):
    query: ListingsQuery
    verified: bool = False
    note: str = UNVERIFIED_NOTE
    products: list[ProductCard] = Field(default_factory=list)
    listings: list[Listing]
    sites: dict[str, int]
    errors: dict[str, str] = Field(default_factory=dict)
    timings_ms: dict[str, int] = Field(
        default_factory=dict, description="How long each shop took, waiting for its rate limit included"
    )
    web_pages_checked: int = 0
    shops_checked: int = Field(default=0, description="Smaller shops whose own search answered")
    shops_unavailable: dict[str, str] = Field(
        default_factory=dict, description="Smaller shops that did not answer this time, with the reason"
    )
    served_from_cache: bool
    total_cost_usd: float
    trace_id: str


class Term(NamedTuple):
    stem: str
    noun: bool


def stem(word: str) -> str:
    word = word.lower()
    return word if len(word) <= MIN_STEM_LENGTH else word[: max(MIN_STEM_LENGTH, len(word) - 2)]


def skeleton(text: str) -> str:
    return _VOWELS_RE.sub("", text.lower())


def query_terms(text: str) -> list[Term]:
    words = [w for w in _WORD_RE.findall(text) if len(w) >= MIN_WORD_LENGTH]
    return [Term(stem(w), not w.lower().endswith(ADJECTIVE_ENDINGS) and not w.isdigit()) for w in words]


def _word_matches(term: Term, word: str) -> bool:
    shape = skeleton(term.stem)
    return word.startswith(term.stem) or (
        len(shape) >= MIN_SKELETON_LENGTH and skeleton(word).startswith(shape)
    )


def _matches(term: Term, words: list[str]) -> bool:
    return any(_word_matches(term, word) for word in words)


def is_side_item(primary: Term, title: str, words: list[str]) -> bool:
    if NOT_THE_PRODUCT_RE.search(title):
        return True
    position = next(i for i, word in enumerate(words) if _word_matches(primary, word))
    return any(word in ACCESSORY_PREPOSITIONS for word in words[max(0, position - 2) : position])


def relevance(terms: list[Term], title: str, details: str = "") -> float | None:
    if not terms:
        return None
    all_title_words = [w.lower() for w in _WORD_RE.findall(title)]
    negated = [
        w for prev, w in zip(["", *all_title_words], all_title_words, strict=False) if prev in NEGATIONS
    ]
    title_words = [
        w for prev, w in zip(["", *all_title_words], all_title_words, strict=False) if prev not in NEGATIONS
    ]
    detail_words = [w.lower() for w in _WORD_RE.findall(details)]
    primary = next((t for t in terms if t.noun), terms[0])
    if not _matches(primary, title_words):
        return None
    excluded = [t for t in terms if _matches(t, negated) and not _matches(t, title_words)]
    in_title = [t for t in terms if _matches(t, title_words)]
    in_details = [t for t in terms if t not in in_title and t not in excluded and _matches(t, detail_words)]
    required = min(math.ceil(len(terms) * MATCH_SHARE), MAX_REQUIRED_TERMS)
    if len(in_title) + len(in_details) < required:
        return None
    score = max(0.0, (len(in_title) + DETAIL_WEIGHT * len(in_details) - len(excluded)) / len(terms))
    if is_side_item(primary, title, title_words):
        score *= SIDE_ITEM_WEIGHT
    return round(score, 3)


def diversify(listings: list[Listing]) -> list[Listing]:
    ordered: list[Listing] = []
    for _, tier in itertools.groupby(sorted(listings, key=_sort_key), key=lambda item: item.relevance):
        queues: dict[str, list[Listing]] = {}
        for item in tier:
            queues.setdefault(item.domain, []).append(item)
        while queues:
            for domain in list(queues):
                ordered.append(queues[domain].pop(0))
                if not queues[domain]:
                    del queues[domain]
    return ordered


def with_small_shops(found: list[Listing], small: set[str], limit: int) -> list[Listing]:
    main = diversify([item for item in found if item.domain not in small])
    extra = diversify([item for item in found if item.domain in small])
    extra = extra[: max(limit // SMALL_SHOPS_SHARE, limit - len(main))]
    return diversify(main[: limit - len(extra)] + extra)


def broader_query(text: str) -> str | None:
    words = text.split()
    return " ".join(words[:BROAD_QUERY_WORDS]) if len(words) > BROAD_QUERY_WORDS else None


def price_matches(query: ListingsQuery, item: Listing) -> bool:
    if query.min_price is None and query.max_price is None:
        return True
    if item.price is None or item.price_kind == PriceKind.WHOLESALE:
        return False
    if query.min_price is not None and item.price < query.min_price:
        return False
    return query.max_price is None or item.price <= query.max_price


async def _no_shops() -> list[ShopResult]:
    return []


async def _no_web() -> tuple[list[Listing], int]:
    return [], 0


def _sort_key(listing: Listing) -> tuple[float, bool, Decimal]:
    return (
        -(listing.relevance or 0.0),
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
        return await asyncio.to_thread(page_listings, page)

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
        shops: ShopSearch | None = None,
    ) -> None:
        self._adapters = adapters
        self._domains = domains
        self._fetch = CostRecordingFetch(fetch)
        self._redis = redis
        self._web = web
        self._shops = shops

    def keyword_domains(self) -> set[str]:
        return set(self._sites())

    def _sites(self, used: bool = False) -> list[str]:
        sites = []
        for adapter in self._adapters.all():
            config = self._domains.get(adapter.domain)
            if not adapter.supports_keywords or config is None or not config.site_search:
                continue
            if used and adapter.domain not in USED_GOODS_SITES:
                continue
            sites.append(adapter.domain)
        return sites

    async def _site_search(
        self, adapter: SiteAdapter, text: str, limit: int, timeout_s: float, failures: list[str]
    ) -> list[Listing]:
        fetch = FailureNotingFetch(self._fetch)
        found = await asyncio.wait_for(adapter.keyword_search(text, fetch, limit), timeout_s)
        if not found and fetch.failure:
            failures.append(fetch.failure)
        return found

    async def _site_all(self, domain: str, texts: list[str]) -> tuple[str, list[Listing], str | None]:
        adapter = self._adapters.for_domain(domain)
        if adapter is None:
            return domain, [], "no adapter"
        deadline = time.monotonic() + SITE_BUDGET_S
        found: list[Listing] = []
        known: set[str] = set()
        failures: list[str] = []
        done = 0
        try:
            for index, text in enumerate(texts):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                limit = PER_SITE_LIMIT if index == 0 else ALTERNATIVE_LIMIT
                batch = await self._site_search(
                    adapter, text, limit, min(remaining, PER_SITE_TIMEOUT_S), failures
                )
                shorter = broader_query(text) if index == 0 else None
                if len(batch) < SPARSE_SITE_RESULTS and shorter is not None:
                    remaining = deadline - time.monotonic()
                    batch += await self._site_search(
                        adapter, shorter, limit, min(remaining, PER_SITE_TIMEOUT_S), failures
                    )
                found += [item for item in batch if item.url not in known]
                known.update(item.url for item in batch)
                done += 1
        except TimeoutError:
            return domain, found, f"timeout after {done} of {len(texts)} queries"
        except Exception as exc:
            log.warning("keyword_search_failed", domain=domain, error=f"{type(exc).__name__}: {exc}")
            return domain, found, type(exc).__name__
        return domain, found, failures[0] if failures else None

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
            timings: dict[str, int] = {}

            async def timed(domain: str) -> tuple[str, list[Listing], str | None]:
                result = await self._site_all(domain, texts)
                timings[domain] = int((time.monotonic() - started) * 1000)
                return result

            texts = list(dict.fromkeys([query.query, *(a.strip() for a in query.alternatives if a.strip())]))
            term_sets = [query_terms(text) for text in texts]
            site_task = asyncio.gather(*(timed(domain) for domain in self._sites(query.used)))
            web_task = self._web.search(query.query) if self._web is not None else _no_web()
            search_shops = query.more_shops and not query.used
            shop_task = self._shops.search(query.query) if self._shops and search_shops else _no_shops()
            results, (web_found, web_pages), shops = await asyncio.gather(site_task, web_task, shop_task)
            results = [*results, ("web", web_found, None)] if self._web is not None else list(results)
            results += [(shop.domain, shop.listings, None) for shop in shops if shop.listings]
            small = {shop.domain for shop in shops}
            listings: list[Listing] = []
            sites: dict[str, int] = {}
            errors: dict[str, str] = {}
            seen: set[str] = set()
            for domain, found, error in results:
                if error:
                    errors[domain] = error
                kept: list[Listing] = []
                for item in found:
                    scores = [relevance(terms, item.title, item.details) for terms in term_sets]
                    score = max((s for s in scores if s is not None), default=None)
                    if (
                        score is None
                        or item.url in seen
                        or (query.used and item.condition != "used")
                        or (query.city and item.city and query.city.lower() not in item.city.lower())
                        or not price_matches(query, item)
                    ):
                        continue
                    seen.add(item.url)
                    kept.append(item.model_copy(update={"relevance": score}))
                if kept or domain not in small:
                    sites[domain] = sites.get(domain, 0) + len(kept)
                listings.extend(kept)
            products, rest = group_listings(with_small_shops(listings, small, query.limit))
            answer = ListingsAnswer(
                query=query,
                products=products,
                listings=diversify(rest),
                web_pages_checked=web_pages,
                shops_checked=sum(shop.error is None for shop in shops),
                shops_unavailable={shop.domain: shop.error for shop in shops if shop.error},
                sites=sites,
                errors=errors,
                timings_ms=timings,
                served_from_cache=False,
                total_cost_usd=float(ledger.total),
                trace_id=trace_id,
            )
            await self._redis.set(
                key, answer.model_dump_json(), ex=INCOMPLETE_CACHE_TTL_S if errors else CACHE_TTL_S
            )
            log.info(
                "listings_search_done",
                query=query.query,
                listings=len(answer.listings),
                products=len(answer.products),
                sites=sites,
                errors=errors,
                shops_unavailable=len(answer.shops_unavailable),
                timings_ms=timings,
                latency_ms=int((time.monotonic() - started) * 1000),
            )
            return answer
