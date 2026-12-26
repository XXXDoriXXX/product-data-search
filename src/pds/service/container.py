from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

import httpx
from redis.asyncio import Redis

from pds.config import Settings
from pds.db.session import Database
from pds.extract.attributes import get_attribute_catalog
from pds.fetch.base import FetchClient
from pds.fetch.factory import build_fetch_client
from pds.fetch.state import FetchMetrics, RedisRateLimiter
from pds.kb.embedding import HashingEmbedder
from pds.kb.repository import KnowledgeBase
from pds.llm.providers import build_llm_provider
from pds.places.categories import get_category_catalog
from pds.places.directory import Directory
from pds.places.geo import Geocoder
from pds.places.google import GoogleMaps
from pds.places.local_map import LocalMap
from pds.places.osm import OpenStreetMap
from pds.redis_client import connect
from pds.registry import DomainRegistry, get_domain_registry
from pds.resolve.service import ResolutionService
from pds.resolve.trust import get_trust_priors
from pds.review.service import ReviewService
from pds.search.base import LocalSearchProvider, SearchProvider
from pds.search.budget import BudgetLedger, SerpCacheStore, get_providers_config
from pds.search.discovery import DiscoveryService
from pds.search.providers import (
    BraveProvider,
    BrightDataProvider,
    SearxngProvider,
    SerperProvider,
    UrlIndexProvider,
)
from pds.service.barcodes import BarcodeResolver
from pds.service.guides import GuideService
from pds.service.inspect import InspectService
from pds.service.judgments import JudgmentStore
from pds.service.listings import CostRecordingFetch, ListingSearchService, WebListings
from pds.service.orchestrator import ProductService
from pds.service.pages import PageService
from pds.service.places import PlacesService
from pds.service.shops import Shop, ShopSearch, get_shops
from pds.service.web_search import InternalFetch, WebSearchService
from pds.sites.registry import AdapterRegistry, get_adapter_registry
from pds.sites.site_search import SiteSearchService

MAPS_TIMEOUT_S = 4.0
MAPS_USER_AGENT = "places-search/1.0"
INTERACTIVE_ENGINE_TIMEOUT_S = 2.0
INTERACTIVE_BURST = 4
INTERACTIVE_MAX_WAIT_S = 1.5


@dataclass
class Container:
    settings: Settings
    db: Database
    redis: Redis
    fetch: FetchClient
    products: ProductService
    review: ReviewService
    metrics: FetchMetrics
    discovery: DiscoveryService
    serp_providers: list[SearchProvider]
    listings: ListingSearchService
    pages: PageService
    web_search: WebSearchService
    places: PlacesService
    maps_client: httpx.AsyncClient

    @property
    def barcodes(self) -> BarcodeResolver:
        return BarcodeResolver(self.products, self.serp_providers, self.pages)

    @property
    def inspect(self) -> InspectService:
        return InspectService(self.pages)

    @property
    def guides(self) -> GuideService:
        return GuideService(self.serp_providers, self.pages)

    async def close(self) -> None:
        await self.fetch.close()
        await self.maps_client.aclose()
        await self.redis.aclose()
        await self.db.dispose()


def build_serp_providers(settings: Settings, fetch: FetchClient, redis: Redis) -> list[SearchProvider]:
    config = get_providers_config()
    searx = config.limits("searxng")
    return [
        SearxngProvider(
            settings.searxng_url,
            fetch,
            redis,
            searx.engines or ["bing", "duckduckgo", "brave", "mojeek", "google"],
            min_interval_s=searx.min_interval_s or 2.0,
            captcha_cooldown_s=searx.captcha_cooldown_s,
        ),
        BraveProvider(settings.brave_api_key, config.limits("brave").cost_per_query_usd),
        SerperProvider(settings.serper_api_key, config.limits("serper").cost_per_query_usd),
    ]


def build_web_search(
    settings: Settings, redis: Redis, budget: BudgetLedger, maps: OpenStreetMap
) -> WebSearchService:
    config = get_providers_config()
    searx = config.limits("searxng")
    providers: list[LocalSearchProvider] = [
        SerperProvider(settings.serper_api_key, config.limits("serper").cost_per_query_usd),
        SearxngProvider(
            settings.searxng_url,
            InternalFetch(INTERACTIVE_ENGINE_TIMEOUT_S + 0.5),
            redis,
            searx.engines,
            min_interval_s=searx.min_interval_s or 2.0,
            captcha_cooldown_s=searx.captcha_cooldown_s,
            lane="searxng-interactive",
            burst=INTERACTIVE_BURST,
            max_wait_s=INTERACTIVE_MAX_WAIT_S,
            engine_timeout_s=INTERACTIVE_ENGINE_TIMEOUT_S,
            empty_may_be_failure=True,
        ),
        BraveProvider(settings.brave_api_key, config.limits("brave").cost_per_query_usd),
        BrightDataProvider(settings.brightdata_api_key, settings.brightdata_zone),
    ]
    return WebSearchService(providers, budget, redis, Directory(maps))


def build_places(
    settings: Settings,
    fetch: FetchClient,
    redis: Redis,
    budget: BudgetLedger,
    web: WebSearchService,
    client: httpx.AsyncClient,
    maps: OpenStreetMap,
) -> PlacesService:
    cost = get_providers_config().limits(GoogleMaps.name).cost_per_query_usd
    return PlacesService(
        geocoder=Geocoder(settings.geocoder_url, client, RedisRateLimiter(redis, prefix="maps")),
        osm=maps,
        google=GoogleMaps(settings.serper_api_key, cost, client),
        web=web,
        fetch=fetch,
        budget=budget,
        redis=redis,
        catalog=get_category_catalog(),
    )


def build_listings(
    adapters: AdapterRegistry,
    registry: DomainRegistry,
    fetch: FetchClient,
    redis: Redis,
    serp: list[SearchProvider],
    budget: BudgetLedger,
    shops: Sequence[Shop],
) -> ListingSearchService:
    keyword_domains = ListingSearchService(adapters, registry, fetch, redis).keyword_domains()
    recording = CostRecordingFetch(fetch)
    small = ShopSearch(shops, recording, redis)
    web = WebListings(serp, budget, recording, keyword_domains)
    return ListingSearchService(adapters, registry, fetch, redis, web=web, shops=small)


def build_container(
    settings: Settings,
    fetch: FetchClient | None = None,
    serp_providers: list[SearchProvider] | None = None,
    redis: Redis | None = None,
    shops: Sequence[Shop] | None = None,
    web_search: WebSearchService | None = None,
) -> Container:
    db = Database(settings.database_url)
    redis = redis or connect(settings.redis_url)
    registry = get_domain_registry()
    fetch = fetch or build_fetch_client(settings, redis, registry)
    catalog = get_attribute_catalog()
    trust = get_trust_priors()
    providers_config = get_providers_config()
    adapters = get_adapter_registry()
    serp = serp_providers if serp_providers is not None else build_serp_providers(settings, fetch, redis)
    discovery = DiscoveryService(
        settings=settings,
        trust=trust,
        providers_config=providers_config,
        budget=BudgetLedger(db, providers_config),
        cache=SerpCacheStore(db, timedelta(days=settings.serp_cache_days)),
        url_index=UrlIndexProvider(db),
        site_search=SiteSearchService(adapters, registry, fetch),
        serp_providers=serp_providers
        if serp_providers is not None
        else build_serp_providers(settings, fetch, redis),
    )
    resolution = ResolutionService(db, trust, catalog, settings)
    products = ProductService(
        settings=settings,
        db=db,
        fetch=fetch,
        discovery=discovery,
        adapters=adapters,
        kb=KnowledgeBase(db, HashingEmbedder(), catalog),
        resolution=resolution,
        judgments=JudgmentStore(db),
        llm=build_llm_provider(settings),
        trust=trust,
        catalog=catalog,
    )
    budget = BudgetLedger(db, providers_config)
    maps_client = httpx.AsyncClient(timeout=MAPS_TIMEOUT_S, headers={"User-Agent": MAPS_USER_AGENT})
    maps = OpenStreetMap(
        settings.overpass_urls,
        maps_client,
        RedisRateLimiter(redis, prefix="maps"),
        get_category_catalog(),
        redis,
        LocalMap(db),
    )
    web_search = web_search or build_web_search(settings, redis, budget, maps)
    return Container(
        settings=settings,
        db=db,
        redis=redis,
        fetch=fetch,
        products=products,
        review=ReviewService(db, resolution),
        metrics=FetchMetrics(redis),
        discovery=discovery,
        serp_providers=serp,
        pages=PageService(adapters, fetch, redis),
        listings=build_listings(
            adapters,
            registry,
            fetch,
            redis,
            serp,
            budget,
            get_shops() if shops is None else shops,
        ),
        web_search=web_search,
        places=build_places(settings, fetch, redis, budget, web_search, maps_client, maps),
        maps_client=maps_client,
    )
