import asyncio
import json
import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import fakeredis
import httpx
import pytest
import respx

from pds.config import Settings, get_settings
from pds.db.session import Database
from pds.domain import Intent, SearchHit
from pds.identity.normalizer import ModelId, normalize_model
from pds.mocks import FixtureFetchClient, StaticSearchProvider
from pds.registry import DomainConfig, DomainRegistry
from pds.resolve.trust import get_trust_priors
from pds.search.base import ProviderUnavailable
from pds.search.budget import BudgetLedger, ProviderLimits, ProvidersConfig, SerpCacheStore
from pds.search.discovery import DiscoveryService
from pds.search.providers import (
    BRAVE_URL,
    BRIGHTDATA_URL,
    SERPER_URL,
    BraveProvider,
    BrightDataProvider,
    SearxngProvider,
    SerperProvider,
    UrlIndexProvider,
)
from pds.search.sitemap_crawler import SitemapCrawler
from pds.sites.site_search import SiteHits

pytestmark = pytest.mark.db

MODEL = normalize_model("RB38T600FSA/UA", "Samsung")


def config(**overrides: ProviderLimits) -> ProvidersConfig:
    search = {
        "url_index": ProviderLimits(),
        "site_search": ProviderLimits(),
        "searxng": ProviderLimits(),
        "brave": ProviderLimits(monthly_requests=10),
        "serper": ProviderLimits(
            monthly_requests=10, monthly_usd=1.0, cost_per_query_usd=0.001, max_queries_per_request=2
        ),
    }
    search.update(overrides)
    return ProvidersConfig(search=search)


def hit(url: str, title: str, provider: str) -> SearchHit:
    return SearchHit(url=url, title=title, provider=provider)


FREE_HITS = [
    hit(
        "https://bt.rozetka.com.ua/ua/samsung_rb38t600fsa_ua/p330272713/", "Samsung RB38T600FSA/UA", "searxng"
    ),
    hit("https://comfy.ua/ua/holodil-nik-samsung-rb38t600fsa-ua.html", "Samsung RB38T600FSA/UA", "searxng"),
    hit("https://hotline.ua/ua/bt-holodilniki/samsung-rb38t600fsa/", "Samsung RB38T600FSA", "searxng"),
    hit("https://ek.ua/ua/cmp/98355/rb38t600fsa-vs-rb38t603fsa/", "RB38T603FSA", "searxng"),
    hit("https://www.samsung.com/pl/support/model/RB38T600FSA/EF/", "RB38T600FSA/EF", "searxng"),
]


class StaticSiteSearch:
    def __init__(self, hits: list[SearchHit], failures: dict[str, str] | None = None) -> None:
        self._hits = hits
        self._failures = failures or {}

    async def search(self, model: ModelId, intent: Intent) -> SiteHits:
        return SiteHits(self._hits, self._failures)


def service(
    db: Database,
    providers_config: ProvidersConfig,
    serp: list[StaticSearchProvider],
    site_hits: list[SearchHit] | None = None,
    failures: dict[str, str] | None = None,
) -> DiscoveryService:
    return DiscoveryService(
        settings=Settings(min_valid_sources=3),
        trust=get_trust_priors(),
        providers_config=providers_config,
        budget=BudgetLedger(db, providers_config),
        cache=SerpCacheStore(db, timedelta(days=7)),
        url_index=UrlIndexProvider(db),
        site_search=StaticSiteSearch(site_hits or [], failures),
        serp_providers=serp,
    )


async def test_free_channels_short_circuit_paid_serp(db: Database) -> None:
    searx = StaticSearchProvider("searxng", lambda q: FREE_HITS)
    serper = StaticSearchProvider("serper", lambda q: [], cost_per_query_usd=0.001)
    result = await service(db, config(), [searx, serper]).discover(MODEL, Intent.SPECS)
    assert serper.queries == []
    domains = [c.domain for c in result.candidates]
    assert "rozetka.com.ua" in domains
    assert "samsung.com" not in domains


async def test_site_search_counts_towards_sufficiency(db: Database) -> None:
    searx = StaticSearchProvider("searxng", lambda q: [])
    result = await service(db, config(), [searx], site_hits=FREE_HITS[:3]).discover(MODEL, Intent.SPECS)
    assert searx.queries == []
    assert {c.channel for c in result.candidates} == {"site_search"}


SMALL_SHOP_HITS = [
    hit(f"https://shop{n}.com.ua/product/samsung-rb38t600fsa-ua", "Samsung RB38T600FSA/UA", "searxng")
    for n in range(20)
]


async def test_offers_always_ask_free_web_search_for_small_shops(db: Database) -> None:
    searx = StaticSearchProvider("searxng", lambda q: SMALL_SHOP_HITS)
    serper = StaticSearchProvider("serper", lambda q: [], cost_per_query_usd=0.001)
    result = await service(db, config(), [searx, serper], site_hits=FREE_HITS[:3]).discover(
        MODEL, Intent.OFFERS
    )
    assert searx.queries
    assert serper.queries == []
    domains = {c.domain for c in result.valid}
    assert {"rozetka.com.ua", "comfy.ua", "hotline.ua"} <= domains
    assert len(domains) > Settings().max_pages_per_request


GT_RACER = normalize_model("B-710", "GT Racer")
SAME_CODE_OTHER_PRODUCTS = [
    hit("https://rozetka.com.ua/ua/318167872/p318167872/", "Навушники Defender OutFit B710", "site_search"),
    hit(
        "https://rozetka.com.ua/ua/318185614/p318185614/", "Навушники Defender B710 Bluetooth", "site_search"
    ),
]
GT_RACER_HITS = [
    hit("https://rozetka.com.ua/ua/gt-racer-b-710-black/p408843024/", "GT Racer B-710 Black", "searxng"),
    *[hit(f"https://shop{n}.com.ua/gt-racer-b-710", "Крісло GT Racer B-710", "searxng") for n in range(15)],
]


async def test_pages_naming_the_brand_win_the_per_shop_slots(db: Database) -> None:
    searx = StaticSearchProvider("searxng", lambda q: GT_RACER_HITS)
    result = await service(db, config(), [searx], site_hits=SAME_CODE_OTHER_PRODUCTS).discover(
        GT_RACER, Intent.OFFERS
    )
    urls = [c.url for c in result.candidates]
    assert "https://rozetka.com.ua/ua/gt-racer-b-710-black/p408843024/" in urls
    assert len([u for u in urls if "shop" in u]) == 15


async def test_paid_serp_runs_when_free_channels_are_thin_and_is_cached(db: Database) -> None:
    searx = StaticSearchProvider("searxng", lambda q: FREE_HITS[:1])
    serper = StaticSearchProvider("serper", lambda q: FREE_HITS[1:3], cost_per_query_usd=0.001)
    svc = service(db, config(), [searx, serper])
    first = await svc.discover(MODEL, Intent.SPECS)
    assert len(serper.queries) == 2
    assert "serper" in first.channels_used
    await svc.discover(MODEL, Intent.SPECS)
    assert len(serper.queries) == 2
    requests, spent = await BudgetLedger(db, config()).usage("serper")
    assert requests == 2
    assert float(spent) == pytest.approx(0.002)


async def test_exhausted_budget_skips_provider(db: Database) -> None:
    searx = StaticSearchProvider("searxng", lambda q: [])
    serper = StaticSearchProvider("serper", lambda q: FREE_HITS, cost_per_query_usd=0.001)
    cfg = config(serper=ProviderLimits(monthly_requests=0, cost_per_query_usd=0.001))
    result = await service(db, cfg, [searx, serper]).discover(MODEL, Intent.SPECS)
    assert serper.queries == []
    assert "budget" in result.channels_skipped["serper"]


async def test_brave_results_are_not_cached(db: Database) -> None:
    brave = StaticSearchProvider("brave", lambda q: FREE_HITS[:1], cacheable=False)
    svc = service(db, config(), [brave])
    await svc.discover(MODEL, Intent.SPECS)
    first_round = len(brave.queries)
    await svc.discover(MODEL, Intent.SPECS)
    assert first_round > 0
    assert len(brave.queries) == first_round * 2


async def test_url_index_hits_are_found_by_model_core(db: Database) -> None:
    fetch = FixtureFetchClient(
        {
            "https://shop.ua/sitemap.xml": """<?xml version="1.0"?>
            <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
            <url><loc>https://shop.ua/p/samsung-rb38t600fsa-ua/</loc></url>
            <url><loc>https://shop.ua/p/samsung-rb38t603fsa-ua/</loc></url>
            <url><loc>https://shop.ua/blog/how-to-choose/</loc></url></urlset>"""
        }
    )
    registry = DomainRegistry(
        [
            DomainConfig(
                domain="shop.ua",
                source_type="top_retailer",
                sitemaps=["https://shop.ua/sitemap.xml"],
                product_url_patterns=["/p/"],
            )
        ]
    )
    stored = await SitemapCrawler(db, fetch, registry).crawl()
    assert stored == {"shop.ua": 2}
    hits = await UrlIndexProvider(db).search_core("RB38T600FSA")
    assert [h.url for h in hits] == ["https://shop.ua/p/samsung-rb38t600fsa-ua/"]


async def test_searxng_disables_engines_that_return_captcha(fixtures_dir: Path) -> None:
    redis = fakeredis.FakeAsyncRedis()
    payload = json.loads((fixtures_dir / "search" / "searxng_samsung_rb38t600fsa.json").read_text("utf-8"))
    payload["unresponsive_engines"] = [["google", "CAPTCHA"], ["mojeek", "timeout"]]
    fetch = FixtureFetchClient()
    provider = SearxngProvider(
        "http://searx:8080", fetch, redis, ["google", "bing", "mojeek"], min_interval_s=0.01
    )
    fetch.add(
        "http://searx:8080/search?q=RB38T600FSA&format=json&language=uk-UA&engines=google%2Cbing%2Cmojeek",
        json.dumps(payload),
    )
    hits = await provider.search("RB38T600FSA")
    assert hits
    assert await provider.active_engines() == ["bing", "mojeek"]
    assert fetch.requests[0].allow_escalation is False
    for engine in ("bing", "mojeek"):
        await provider.disable_engine(engine, "CAPTCHA")
    with pytest.raises(ProviderUnavailable):
        await provider.search("RB38T600FSA")


@respx.mock
async def test_serper_provider_sends_ukrainian_locale(fixtures_dir: Path) -> None:
    sample = json.loads((fixtures_dir / "search" / "serper_schema_sample.json").read_text())
    route = respx.post(SERPER_URL).mock(return_value=httpx.Response(200, json=sample))
    hits = await SerperProvider("key", 0.001).search('Samsung "RB38T600FSA"')
    sent = json.loads(route.calls[0].request.content)
    assert sent["gl"] == "ua"
    assert sent["hl"] == "uk"
    assert route.calls[0].request.headers["X-API-KEY"] == "key"
    assert hits[0].provider == "serper"


@respx.mock
async def test_brave_provider_reports_bad_key() -> None:
    respx.get(BRAVE_URL).mock(return_value=httpx.Response(401))
    with pytest.raises(ProviderUnavailable):
        await BraveProvider("bad").search("x")


async def test_providers_without_keys_are_unavailable() -> None:
    assert not SerperProvider(None, 0.001).available
    assert not BraveProvider(None).available
    with pytest.raises(ProviderUnavailable):
        await SerperProvider(None, 0.001).search("x")


@respx.mock
async def test_brightdata_reads_bing_in_the_asked_language() -> None:
    page = {"link": "https://a.ua/", "title": "Піца", "description": "Меню", "global_rank": 1}
    answer = httpx.Response(
        200, json={"organic": [page, {"title": "без адреси"}, {"link": "http://[broken"}]}
    )
    route = respx.post(BRIGHTDATA_URL).mock(return_value=answer)
    [found] = await BrightDataProvider("key", "zone1").search("піца Калуш")
    request = route.calls[0].request
    sent = json.loads(request.content)
    assert (found.url, found.title, found.snippet) == ("https://a.ua/", "Піца", "Меню")
    assert request.headers["Authorization"] == "Bearer key"
    assert sent["zone"] == "zone1"
    asked = parse_qs(urlsplit(sent["url"]).query)
    assert asked == {
        **{"q": ["піца Калуш"], "cc": ["ua"], "setLang": ["uk"], "mkt": ["uk-UA"]},
        "brd_json": ["1"],
    }


@respx.mock
async def test_brightdata_refusal_is_reported_without_the_key() -> None:
    respx.post(BRIGHTDATA_URL).mock(return_value=httpx.Response(401, text="bad secret-key"))
    with pytest.raises(ProviderUnavailable, match=re.escape("brightdata refused the request: 401")):
        await BrightDataProvider("secret-key", "zone1").search("x")


@respx.mock
@pytest.mark.parametrize("body", ['{"organic": []}', "response body was rejected"])
async def test_a_useless_brightdata_page_is_a_failure(body: str) -> None:
    respx.post(BRIGHTDATA_URL).mock(return_value=httpx.Response(200, text=body))
    with pytest.raises(ProviderUnavailable):
        await BrightDataProvider("key", "zone1").search("x")


async def test_parallel_requests_never_pass_the_monthly_limit(db: Database) -> None:
    ledger = BudgetLedger(db, config(brightdata=ProviderLimits(monthly_requests=5, count_attempts=True)))
    allowed = await asyncio.gather(*(ledger.reserve("brightdata") for _ in range(12)))
    assert allowed.count(True) == 5
    assert (await ledger.usage("brightdata"))[0] == 5


def test_brightdata_stays_below_its_free_credits() -> None:
    limits = ProvidersConfig.load(get_settings().providers_file).limits("brightdata")
    assert limits.count_attempts
    assert limits.monthly_requests is not None
    assert limits.monthly_requests < 5000


def test_provider_config_file_loads() -> None:
    loaded = ProvidersConfig.load(get_settings().providers_file)
    assert loaded.limits("serper").cost_per_query_usd == 0.001
    assert loaded.limits("brave").monthly_requests == 2000


async def test_shops_that_could_not_be_searched_are_named(db: Database) -> None:
    failures = {"hotline.ua": "blocked"}
    result = await service(db, config(), [], failures=failures).discover(MODEL, Intent.OFFERS)
    assert result.failed_sites == failures
