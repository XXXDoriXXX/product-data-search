import asyncio
import json
from decimal import Decimal

import fakeredis
import pytest

from picklens.domain import Availability, Listing, PriceKind, SearchHit
from picklens.fetch.base import FetchClient
from picklens.mocks import FixtureFetchClient, StaticSearchProvider
from picklens.registry import get_domain_registry
from picklens.service.listings import (
    ALTERNATIVE_LIMIT,
    MAX_ALTERNATIVES,
    PER_SITE_LIMIT,
    ListingSearchService,
    ListingsQuery,
    WebListings,
    diversify,
    price_matches,
    query_terms,
    relevance,
)
from picklens.sites.adapters.allo import ADAPTER as ALLO
from picklens.sites.adapters.allo import search_url as allo_search_url
from picklens.sites.adapters.olx import ADAPTER as OLX
from picklens.sites.adapters.olx import KEYWORD_PAGE_SIZE, keyword_url
from picklens.sites.adapters.rozetka import ADAPTER as ROZETKA
from picklens.sites.adapters.rozetka import MAIN_API, SEARCH_API, api_url
from picklens.sites.base import SiteAdapter
from picklens.sites.registry import AdapterRegistry, get_adapter_registry
from tests.sites.helpers import fixture_text

QUERY = "крісло офісне"


def fixtures() -> FixtureFetchClient:
    return FixtureFetchClient(
        {
            keyword_url(QUERY, 0, KEYWORD_PAGE_SIZE): fixture_text("olx.ua", "search_office_chair.json.gz"),
            allo_search_url(QUERY): fixture_text("allo.ua", "search_office_chair.html.gz"),
            api_url(SEARCH_API, text=QUERY): json.dumps({"data": {"goods": [{"id": 330272713}]}}),
            api_url(MAIN_API, goodsId="330272713"): fixture_text("rozetka.com.ua", "main_330272713.json.gz"),
        }
    )


def test_stems_survive_ukrainian_inflection() -> None:
    terms = query_terms(QUERY)
    assert [t.stem for t in terms] == ["кріс", "офіс"]
    assert [t.noun for t in terms] == [True, False]
    assert relevance(terms, "РОЗПРОДАЖ офісних крісел") == 1.0
    assert relevance(terms, "Офісний стілець") is None


def test_the_product_noun_must_be_in_the_title_and_other_words_may_be_in_specs() -> None:
    terms = query_terms("крісло офісне сітка підголовник")
    full = relevance(terms, "Крісло офісне з підголовником, спинка сітка")
    partial = relevance(terms, "Крісло офісне Special4You Alera")
    from_specs = relevance(terms, "Крісло офісне AGN09-8", "Матеріал оббивки: Сітка; Підголовник: так")
    assert full == 1.0
    assert partial is not None
    assert from_specs is not None
    assert partial < from_specs < full
    assert relevance(terms, "Сітка для крісла", "") is not None
    assert relevance(terms, "Підголовник для автомобіля сітка") is None
    assert relevance(terms, "Стілець офісний", "Сітка; підголовник") is None


def test_accessories_and_broken_items_rank_below_the_product_itself() -> None:
    terms = query_terms("пилосос безмішковий")
    product = relevance(terms, "Пилосос безмішковий Philips FC9334/09")
    accessory = relevance(terms, "Набір фільтрів для безмішкового пилососа Philips XV1210/01")
    broken = relevance(terms, "Пилосос безмішковий LG (не працює)")
    parts = relevance(terms, "Пилосос Samsung безмішковий під ремонт / запчастини")
    assert product == 1.0
    assert accessory is not None
    assert broken is not None
    assert parts is not None
    assert max(accessory, broken, parts) < 0.5


def test_words_after_without_count_against_the_listing() -> None:
    terms = query_terms("крісло офісне сітка підголовник")
    with_headrest = relevance(terms, "Офісне крісло з підголовником, сидіння сітка")
    without = relevance(terms, "Офісне крісло без підголовника, сидіння сітка")
    assert with_headrest == 1.0
    assert without is not None
    assert without < 0.75


def test_equal_scores_alternate_between_shops() -> None:
    def item(shop: str, price: int) -> Listing:
        return Listing(
            title="t",
            url=f"https://{shop}/{price}",
            domain=shop,
            shop=shop,
            price=Decimal(price),
            relevance=1.0,
        )

    ordered = diversify(
        [item("olx.ua", 100), item("olx.ua", 200), item("olx.ua", 300), item("comfy.ua", 900)]
    )
    assert [i.domain for i in ordered] == ["olx.ua", "comfy.ua", "olx.ua", "olx.ua"]


def test_long_descriptions_need_the_product_and_one_more_word() -> None:
    terms = query_terms("ергономічне крісло сітчаста спинка регульований підголовник")
    assert relevance(terms, "Крісло офісне Sihoo M18 ергономічне") is not None
    assert relevance(terms, "Крісло офісне Sihoo M18") is None


def test_spelling_variants_and_shop_wording_still_match() -> None:
    terms = query_terms("кавоварка ріжкова")
    assert relevance(terms, "Кавоварка рожкова SENCOR black SES4090SS") == 1.0
    assert relevance(terms, "Кавоварка DELONGHI EC 685 W Dedica") is not None
    assert relevance(terms, "Кавомашина PHILIPS EP5547/90") is None
    bikes = query_terms("дитячий велосипед 16 дюймів")
    assert relevance(bikes, "Двоколісний велосипед X-Treme STARGIRL", "Діаметр коліс: 16 дюймів") is not None
    assert relevance(bikes, "Велосипед Ardis Lido 26 рама 16.5") is None


async def test_olx_keyword_search_returns_priced_listings_without_personal_data() -> None:
    listings = await OLX.keyword_search(QUERY, fixtures(), 20)
    assert len(listings) == 20
    assert all(item.domain == "olx.ua" and item.shop == "OLX" for item in listings)
    assert any(item.condition == "used" for item in listings)
    assert any(item.price is not None and item.city for item in listings)
    assert all("user" not in item.details.lower() for item in listings)
    assert sum(item.negotiable for item in listings) == 8
    assert all(item.negotiable is False or item.price is not None for item in listings)


async def test_olx_previous_price_becomes_old_price() -> None:
    query = "пральна машина Bosch WAN28263UA"
    fetch = FixtureFetchClient(
        {keyword_url(query, 0, KEYWORD_PAGE_SIZE): fixture_text("olx.ua", "search_wan28263ua.json.gz")}
    )
    listings = await OLX.keyword_search(query, fetch, 50)
    discounted = [item for item in listings if item.old_price is not None]
    assert discounted
    assert all(item.price is not None and item.old_price > item.price for item in discounted)


async def test_allo_keyword_search_reads_listing_state() -> None:
    listings = await ALLO.keyword_search(QUERY, fixtures(), 20)
    titles = [item.title for item in listings]
    assert "Крісло офісне GT Racer B-519 Gray" in titles
    assert all(item.url.startswith("https://allo.ua/") for item in listings)


async def test_rozetka_keyword_search_resolves_ids_to_titles_and_prices() -> None:
    listings = await ROZETKA.keyword_search(QUERY, fixtures(), 20)
    assert [item.title for item in listings] == ["Двокамерний холодильник Samsung RB38T600FSA/UA"]
    assert listings[0].price is not None
    assert listings[0].availability == Availability.OUT_OF_STOCK


async def test_listing_service_filters_by_words_condition_and_caches() -> None:
    fetch = fixtures()
    service = ListingSearchService(
        get_adapter_registry(), get_domain_registry(), fetch, fakeredis.FakeAsyncRedis()
    )
    answer = await service.search(ListingsQuery(query=QUERY))
    assert not answer.verified
    assert {"olx.ua", "allo.ua", "rozetka.com.ua"} <= set(answer.sites)
    assert answer.sites["rozetka.com.ua"] == 0
    assert answer.sites["olx.ua"] == 24
    assert all(item.relevance is not None and item.relevance > 0 for item in answer.listings)
    scores = [item.relevance or 0 for item in answer.listings]
    assert scores == sorted(scores, reverse=True)
    requests_before = len(fetch.requests)
    again = await service.search(ListingsQuery(query=QUERY))
    assert again.served_from_cache
    assert len(fetch.requests) == requests_before
    used = await service.search(ListingsQuery(query=QUERY, used=True, city="Київ"))
    assert used.listings
    assert all(item.condition == "used" for item in used.listings)
    assert all(item.city is None or "Київ" in item.city for item in used.listings)
    assert all(isinstance(item.price, Decimal | None) for item in used.listings)


async def test_price_filter_keeps_one_item_prices_inside_the_range() -> None:
    service = ListingSearchService(
        get_adapter_registry(), get_domain_registry(), fixtures(), fakeredis.FakeAsyncRedis()
    )
    answer = await service.search(ListingsQuery(query=QUERY, min_price=Decimal(500), max_price=Decimal(1500)))
    found = answer.listings + [offer for card in answer.products for offer in card.offers]
    assert found
    assert all(item.price is not None and 500 <= item.price <= 1500 for item in found)
    assert all(item.price_kind != PriceKind.WHOLESALE for item in found)


def test_wholesale_and_unpriced_listings_fail_any_price_filter() -> None:
    bounded = ListingsQuery(query=QUERY, max_price=Decimal(3500))
    wholesale = Listing(
        title="t", url="u", domain="d", shop="s", price=Decimal(100), price_kind=PriceKind.WHOLESALE
    )
    unpriced = Listing(title="t", url="u", domain="d", shop="s")
    assert not price_matches(bounded, wholesale)
    assert not price_matches(bounded, unpriced)
    assert price_matches(ListingsQuery(query=QUERY), unpriced)


class ShortQueryShop(SiteAdapter):
    domain = "eldorado.ua"
    supports_keywords = True

    def __init__(self) -> None:
        self.queries: list[str] = []

    async def keyword_search(self, text: str, fetch: FetchClient, limit: int) -> list[Listing]:
        self.queries.append(text)
        if text != "крісло офісне":
            return []
        return [
            Listing(
                title="Крісло офісне AGN-1",
                url="https://eldorado.ua/1",
                domain=self.domain,
                shop="E",
                details="Матеріал: сітка; підголовник",
            ),
            Listing(title="Крісло офісне AGN-2", url="https://eldorado.ua/2", domain=self.domain, shop="E"),
        ]


async def test_sparse_sites_are_asked_again_with_a_shorter_query() -> None:
    shop = ShortQueryShop()
    service = ListingSearchService(
        AdapterRegistry([shop]), get_domain_registry(), FixtureFetchClient({}), fakeredis.FakeAsyncRedis()
    )
    answer = await service.search(ListingsQuery(query="крісло офісне сітка підголовник"))
    assert shop.queries == ["крісло офісне сітка підголовник", "крісло офісне"]
    assert [item.url for item in answer.listings] == ["https://eldorado.ua/1", "https://eldorado.ua/2"]
    assert answer.sites["eldorado.ua"] == 2


class BrandShop(SiteAdapter):
    domain = "moyo.ua"
    supports_keywords = True

    def __init__(self) -> None:
        self.queries: list[str] = []

    async def keyword_search(self, text: str, fetch: FetchClient, limit: int) -> list[Listing]:
        self.queries.append(text)
        catalog = {
            "крісло Sihoo": [("Крісло офісне Sihoo M18", "https://moyo.ua/s1")],
            "крісло Steelcase": [("Крісло Steelcase Think", "https://moyo.ua/t1")],
            "крісло офісне": [
                ("Крісло офісне Sihoo M18", "https://moyo.ua/s1"),
                ("Крісло офісне AGN", "https://moyo.ua/a1"),
            ],
        }
        return [
            Listing(title=title, url=url, domain=self.domain, shop="MOYO")
            for title, url in catalog.get(text, [])
        ]


async def test_alternative_queries_are_searched_and_merged_without_duplicates() -> None:
    shop = BrandShop()
    service = ListingSearchService(
        AdapterRegistry([shop]), get_domain_registry(), FixtureFetchClient({}), fakeredis.FakeAsyncRedis()
    )
    answer = await service.search(
        ListingsQuery(query="крісло офісне", alternatives=["крісло Sihoo", "крісло Steelcase"])
    )
    assert sorted(shop.queries) == ["крісло Sihoo", "крісло Steelcase", "крісло офісне"]
    assert sorted(item.url for item in answer.listings) == [
        "https://moyo.ua/a1",
        "https://moyo.ua/s1",
        "https://moyo.ua/t1",
    ]
    assert answer.sites["moyo.ua"] == 3
    assert all(item.relevance == 1.0 for item in answer.listings)


class SlowShop(SiteAdapter):
    domain = "rozetka.com.ua"
    supports_keywords = True

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    async def keyword_search(self, text: str, fetch: FetchClient, limit: int) -> list[Listing]:
        self.calls.append((text, limit))
        if text == "крісло Sihoo":
            await asyncio.sleep(10)
        return [
            Listing(
                title=f"{text} model",
                url=f"https://rozetka.com.ua/{len(self.calls)}",
                domain=self.domain,
                shop="R",
            )
        ]


async def test_a_slow_alternative_keeps_what_the_site_already_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("picklens.service.listings.SITE_BUDGET_S", 0.5)
    shop = SlowShop()
    service = ListingSearchService(
        AdapterRegistry([shop]), get_domain_registry(), FixtureFetchClient({}), fakeredis.FakeAsyncRedis()
    )
    answer = await service.search(
        ListingsQuery(query="крісло офісне", alternatives=["крісло Sihoo", "крісло AGN"])
    )
    assert shop.calls[0] == ("крісло офісне", PER_SITE_LIMIT)
    assert shop.calls[1] == ("крісло Sihoo", ALTERNATIVE_LIMIT)
    assert [item.title for item in answer.listings] == ["крісло офісне model"]
    assert answer.errors["rozetka.com.ua"] == "timeout after 1 of 3 queries"


async def test_used_search_only_asks_classified_sites() -> None:
    shop = BrandShop()
    olx = ShortQueryShop()
    olx.domain = "olx.ua"
    service = ListingSearchService(
        AdapterRegistry([shop, olx]),
        get_domain_registry(),
        FixtureFetchClient({}),
        fakeredis.FakeAsyncRedis(),
    )
    await service.search(ListingsQuery(query="крісло офісне", used=True))
    assert shop.queries == []
    assert olx.queries


def test_extra_alternatives_are_dropped_instead_of_failing() -> None:
    query = ListingsQuery(query="крісло", alternatives=[f"крісло {n}" for n in range(15)])
    assert len(query.alternatives) == MAX_ALTERNATIVES


CATEGORY_PAGE = (
    """<!doctype html><html><head><title>Офісні крісла</title>
<script type="application/ld+json">{"@type": "ItemList", "itemListElement": [
 {"@type": "ListItem", "item": {"@type": "Product", "name": "Крісло офісне Special4You Nero",
  "url": "https://mebli-shop.com.ua/p/nero",
  "offers": {"@type": "Offer", "price": "3450", "priceCurrency": "UAH",
  "availability": "https://schema.org/InStock"}}},
 {"@type": "ListItem", "item": {"@type": "Product", "name": "Стіл письмовий", "url": "https://mebli-shop.com.ua/p/desk"}}
]}</script></head><body>"""
    + "x" * 2000
    + "</body></html>"
)


async def test_web_listings_add_long_tail_shops_found_by_search() -> None:
    class FreeBudget:
        async def allows(self, provider: str, cost: float) -> bool:
            return True

        async def record(self, provider: str, cost: float) -> None:
            return None

    fetch = fixtures()
    fetch.add("https://mebli-shop.com.ua/catalog/office-chairs", CATEGORY_PAGE)
    searx = StaticSearchProvider(
        "searxng",
        lambda q: [
            SearchHit(
                url="https://mebli-shop.com.ua/catalog/office-chairs",
                title="Офісні крісла",
                provider="searxng",
            ),
            SearchHit(url="https://www.olx.ua/uk/list/q-krislo/", title="OLX", provider="searxng"),
            SearchHit(url="https://www.youtube.com/watch?v=1", title="video", provider="searxng"),
        ],
    )
    web = WebListings([searx], FreeBudget(), fetch, {"olx.ua", "rozetka.com.ua", "allo.ua"})
    service = ListingSearchService(
        get_adapter_registry(), get_domain_registry(), fetch, fakeredis.FakeAsyncRedis(), web=web
    )
    answer = await service.search(ListingsQuery(query=QUERY))
    assert answer.web_pages_checked == 1
    assert answer.sites["web"] == 1
    web_items = [item for item in answer.listings if item.domain == "mebli-shop.com.ua"]
    assert [(item.title, str(item.price)) for item in web_items] == [
        ("Крісло офісне Special4You Nero", "3450")
    ]
    assert searx.queries == [f"{QUERY} купити"]


async def test_rozetka_follows_category_redirect_for_generic_queries() -> None:
    fetch = FixtureFetchClient(
        {
            api_url(SEARCH_API, text=QUERY): fixture_text("rozetka.com.ua", "search_office_chair.json.gz"),
            "https://rozetka.com.ua/ua/ofisnye-kresla-i-stulya/c154072/": fixture_text(
                "rozetka.com.ua", "category_office_chairs.html.gz"
            ),
        }
    )
    listings = await ROZETKA.keyword_search(QUERY, fetch, 40)
    assert len(listings) >= 20
    assert all(item.shop == "Rozetka" and item.url.startswith("https://") for item in listings)
    assert sum(1 for item in listings if item.price is not None) >= 10
    assert all("&#39;" not in item.title for item in listings)
