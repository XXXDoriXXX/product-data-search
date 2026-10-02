import json
from decimal import Decimal

import fakeredis

from pds.domain import Availability, Listing, PriceKind, SearchHit
from pds.mocks import FixtureFetchClient, StaticSearchProvider
from pds.registry import get_domain_registry
from pds.service.listings import (
    ListingSearchService,
    ListingsQuery,
    WebListings,
    is_relevant,
    price_matches,
    query_stems,
)
from pds.sites.adapters.allo import ADAPTER as ALLO
from pds.sites.adapters.allo import search_url as allo_search_url
from pds.sites.adapters.olx import ADAPTER as OLX
from pds.sites.adapters.olx import KEYWORD_PAGE_SIZE, keyword_url
from pds.sites.adapters.rozetka import ADAPTER as ROZETKA
from pds.sites.adapters.rozetka import MAIN_API, SEARCH_API, api_url
from pds.sites.registry import get_adapter_registry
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
    stems = query_stems(QUERY)
    assert stems == ["кріс", "офіс"]
    assert is_relevant(stems, "РОЗПРОДАЖ офісних крісел")
    assert not is_relevant(stems, "Офісний стілець")
    assert not is_relevant(stems, "Крісло геймерське Cougar Armor")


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
    assert all(is_relevant(query_stems(QUERY), item.title) for item in answer.listings)
    prices = [item.price for item in answer.listings if item.price is not None]
    assert prices == sorted(prices)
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
