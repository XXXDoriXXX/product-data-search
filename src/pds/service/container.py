from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from redis.asyncio import Redis

from pds.config import Settings
from pds.db.session import Database
from pds.extract.attributes import get_attribute_catalog
from pds.fetch.base import FetchClient
from pds.fetch.factory import build_fetch_client
from pds.fetch.state import FetchMetrics
from pds.kb.embedding import HashingEmbedder
from pds.kb.repository import KnowledgeBase
from pds.llm.providers import build_llm_provider
from pds.redis_client import connect
from pds.registry import DomainRegistry, get_domain_registry
from pds.resolve.service import ResolutionService
from pds.resolve.trust import get_trust_priors
from pds.review.service import ReviewService
from pds.search.base import SearchProvider
from pds.search.budget import BudgetLedger, SerpCacheStore, get_providers_config
from pds.search.discovery import DiscoveryService
from pds.search.providers import BraveProvider, SearxngProvider, SerperProvider, UrlIndexProvider
from pds.service.barcodes import BarcodeResolver
from pds.service.guides import GuideService
from pds.service.inspect import InspectService
from pds.service.judgments import JudgmentStore
from pds.service.listings import CostRecordingFetch, ListingSearchService, WebListings
from pds.service.orchestrator import ProductService
from pds.service.pages import PageService
from pds.service.shops import Shop, ShopSearch, get_shops
from pds.sites.registry import AdapterRegistry, get_adapter_registry
from pds.sites.site_search import SiteSearchService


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
    web = WebListings(serp, budget, recording, keyword_domains | small.domains)
    return ListingSearchService(adapters, registry, fetch, redis, web=web, shops=small)


def build_container(
    settings: Settings,
    fetch: FetchClient | None = None,
    serp_providers: list[SearchProvider] | None = None,
    redis: Redis | None = None,
    shops: Sequence[Shop] | None = None,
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
            BudgetLedger(db, providers_config),
            get_shops() if shops is None else shops,
        ),
    )
