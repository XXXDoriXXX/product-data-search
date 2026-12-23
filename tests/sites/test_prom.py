from datetime import datetime
from decimal import Decimal

import pytest

from pds.domain import Availability, Intent, PriceKind
from pds.identity.matcher import CandidateEvidence, decide_identity
from pds.identity.normalizer import normalize_model
from pds.mocks import FixtureFetchClient
from pds.sites.adapters.prom import ADAPTER, apollo_cache, is_accessory, search_url, ssr_skipped
from pds.sites.base import UnreadablePage
from tests.sites.helpers import fixture_text

DOMAIN = "prom.ua"
FRIDGE_URL = "https://prom.ua/ua/p1936295072-holodilnik-samsung-rb38t600fsaua.html"
WASHER_URL = "https://prom.ua/ua/p1794773280-stiralnaya-mashina-indesit.html"
SEAL_URL = "https://prom.ua/ua/p1478531265-manzheta-lyuka-dlya.html"
FRIDGE = normalize_model("RB38T600FSA/UA", "Samsung")
WASHER = normalize_model("OMTWSE 61051 WK UA", "Indesit")
LG = normalize_model("F2J3WS2W", "LG")


def client() -> FixtureFetchClient:
    return FixtureFetchClient(
        {
            FRIDGE_URL: fixture_text(DOMAIN, "product_rb38t600fsa_1936295072.html.gz"),
            WASHER_URL: fixture_text(DOMAIN, "product_omtwse61051wk_1794773280.html.gz"),
            SEAL_URL: fixture_text(DOMAIN, "product_door_seal_1478531265.html.gz"),
            search_url("F2J3WS2W"): fixture_text(DOMAIN, "search_f2j3ws2w.html.gz"),
            search_url("RB38T600FSA"): fixture_text(DOMAIN, "search_rb38t600fsa.html.gz"),
            search_url("OMTWSE61051WK"): fixture_text(DOMAIN, "search_omtwse61051wk.html.gz"),
            search_url("SMS4HVI33E"): fixture_text(DOMAIN, "search_ssr_skipped.html.gz"),
        }
    )


def test_product_urls() -> None:
    assert ADAPTER.is_product_url(FRIDGE_URL)
    assert ADAPTER.is_product_url("https://prom.ua/p1936295072-holodilnik-samsung-rb38t600fsaua.html")
    assert not ADAPTER.is_product_url(
        "https://prom.ua/ua/m366348339685318612-stiralnaya-mashina-indesit.html"
    )
    assert not ADAPTER.is_product_url("https://prom.ua/ua/Holodilniki")
    assert not ADAPTER.is_product_url(search_url("F2J3WS2W"))
    assert ADAPTER.product_request(FRIDGE_URL).url == FRIDGE_URL


async def test_extract_fast_cache_card_with_seller_specs() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(FRIDGE_URL))
    record = await ADAPTER.extract(FRIDGE_URL, page, fetch)
    assert record is not None
    assert len(fetch.requests) == 1
    assert record.extractor == "adapter:prom:json"
    assert record.title == "Холодильник Samsung RB38T600FSA/UA"
    assert record.brand == "Samsung"
    assert record.model_strings == []
    assert record.gtins == []
    specs = {s.label: s for s in record.specs}
    assert specs["Загальний обсяг (корисний)"].value == "385 л"
    assert specs["Рівень шуму"].value == "37 дБ"
    assert specs["Габарити (ВхШхГ)"].value == "203x59.5x65.8 см"
    assert specs["Рівень шуму"].group == "Користувальницькі характеристики"
    offer = record.offers[0]
    assert offer.price == Decimal("23729")
    assert offer.availability == Availability.OUT_OF_STOCK
    assert offer.shop == "Smart House"
    assert offer.condition == "new"
    assert offer.url == FRIDGE_URL
    assert record.reviews == []
    assert "Рівень шуму: 37 дБ" in record.page_text
    decision = decide_identity(
        FRIDGE,
        CandidateEvidence(url=FRIDGE_URL, brand=record.brand, title=record.title, page_text=record.page_text),
    )
    assert decision.accepted


async def test_extract_normalized_cache_card_in_stock() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is not None
    assert record.extractor == "adapter:prom:json"
    assert record.title == "Пральна машина INDESIT OMTWSE 61051 WK UA"
    assert record.brand == "Indesit"
    assert record.breadcrumbs[-1] == "Пральні машини"
    assert {s.label: s.value for s in record.specs} == {"Виробник": "Indesit", "Країна виробник": "Польща"}
    offer = record.offers[0]
    assert offer.price == Decimal("14703")
    assert offer.availability == Availability.IN_STOCK
    assert offer.shop == '"Орбіта"'
    assert (record.description or "").startswith("3 швидкі програми")


async def test_extract_reviews_without_author_names() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(SEAL_URL))
    record = await ADAPTER.extract(SEAL_URL, page, fetch)
    assert record is not None
    assert record.rating_value == 5.0
    assert record.rating_count == 3
    assert [r.text for r in record.reviews] == ["Все сподобалось. Працює.", "Чудово", "Супер"]
    assert record.reviews[0].rating == 5.0
    assert record.reviews[0].published_at == datetime.fromisoformat("2026-08-22T09:31:48.151970+00:00")
    assert all("Василь" not in r.text for r in record.reviews)
    assert record.offers[0].shop == 'Інтернет-магазин "Merloni"'


async def test_search_keeps_matching_titles_and_drops_parts() -> None:
    fetch = client()
    hits = await ADAPTER.search(LG, Intent.OFFERS, fetch)
    assert fetch.requests[0].url == "https://prom.ua/ua/search?search_term=F2J3WS2W"
    assert len(hits) == 10
    assert all("Манжета" not in h.title for h in hits)
    assert hits[0].url == "https://prom.ua/ua/p2389385005-stiralnaya-mashina-f2j3ws2w.html"
    assert hits[0].price == Decimal("17199")
    assert hits[0].snippet == "Феєрія"
    placeholder = next(h for h in hits if h.url.endswith("p2303655873-pralna-mashina-f2j3ws2w.html"))
    assert placeholder.price is None


async def test_search_rejects_neighbour_models() -> None:
    fetch = client()
    hits = await ADAPTER.search(FRIDGE, Intent.OFFERS, fetch)
    titles = [h.title for h in hits]
    assert "Холодильник Samsung RB38T600FSA/UA" in titles
    assert all("RB34T600" not in t and "RB38T603" not in t and "RB38T676" not in t for t in titles)
    assert all("RB38T600ESA" not in t and "парасолька" not in t for t in titles)
    washers = await ADAPTER.search(WASHER, Intent.OFFERS, fetch)
    assert washers[0].url == WASHER_URL
    assert all("OMTWSA" not in h.title and "BWSE" not in h.title for h in washers)
    assert any("УЦІНКА" in h.title for h in washers)


async def test_search_escalates_when_ssr_is_skipped() -> None:
    fetch = client()
    with pytest.raises(UnreadablePage):
        await ADAPTER.search(normalize_model("SMS4HVI33E", "Bosch"), Intent.OFFERS, fetch)
    assert [r.min_level for r in fetch.requests] == [None, 2]
    assert ssr_skipped(fixture_text(DOMAIN, "search_ssr_skipped.html.gz"))
    assert not ssr_skipped(fixture_text(DOMAIN, "search_f2j3ws2w.html.gz"))


async def test_extract_falls_back_without_state() -> None:
    fetch = FixtureFetchClient({FRIDGE_URL: "<html><body><h1>x</h1></body></html>"})
    page = await fetch.fetch(ADAPTER.product_request(FRIDGE_URL))
    record = await ADAPTER.extract(FRIDGE_URL, page, fetch)
    assert record is None or record.extractor != "adapter:prom:json"
    assert apollo_cache("<html></html>") is None


def test_is_accessory_checks_text_before_model() -> None:
    assert is_accessory(LG, "Манжета люка для пральної машини LG F2J3WS2W F2J3HS2W")
    assert not is_accessory(LG, "Пральна машина вузька LG F2J3WS2W")
    assert not is_accessory(LG, "Пральна машина LG F2J3WS2W для дому")


async def test_keyword_search_returns_all_listings_with_seller_and_city() -> None:
    fetch = FixtureFetchClient(
        {search_url("крісло офісне"): fixture_text(DOMAIN, "keyword_office_chair.html.gz")}
    )
    listings = await ADAPTER.keyword_search("крісло офісне", fetch, 40)
    assert len(listings) == 29
    assert all(item.url.startswith("https://prom.ua/ua/p") and item.domain == DOMAIN for item in listings)
    assert all(item.price is not None for item in listings)
    homart = next(item for item in listings if item.title == "Крісло офісне Homart Senso чорний (9622)")
    assert homart.url == "https://prom.ua/ua/p1755500188-kreslo-ofisnoe-homart.html"
    assert homart.shop == "Інтернет магазин tsarsky-shop.com.ua"
    assert homart.price == Decimal("1150")
    assert homart.availability == Availability.IN_STOCK
    assert homart.city == "Львівська область"
    assert (homart.seller_positive_percent, homart.seller_reviews) == (99, 1899)
    assert "продавець" not in homart.details
    assert listings[0].price == Decimal("1990")
    assert listings[0].old_price == Decimal("3980")
    assert all(item.price_kind == PriceKind.EXACT for item in listings)
    rated = [item for item in listings if item.rating is not None]
    assert rated
    assert all(item.rating_count for item in rated)
    assert all(item.rating is None or item.rating <= 5 for item in listings)
    wholesale = [item for item in listings if "опт від" in item.details]
    assert wholesale
    assert all(item.price_kind == PriceKind.EXACT for item in wholesale)
    assert any(item.availability == Availability.ON_ORDER for item in listings)
    assert len(await ADAPTER.keyword_search("крісло офісне", fetch, 5)) == 5
