from datetime import UTC, datetime
from decimal import Decimal

from picklens.domain import Availability, Intent
from picklens.identity.matcher import CandidateEvidence, decide_identity
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.sites.adapters.foxtrot import ADAPTER, keyword_url, search_url
from tests.sites.helpers import fixture_client

DOMAIN = "foxtrot.com.ua"
PRODUCT_URL = "https://www.foxtrot.com.ua/uk/shop/holodilniki_samsung_rb38c676es9ua.html"
WASHER_URL = "https://www.foxtrot.com.ua/uk/shop/stiralniye-mashiniy-electrolux-ew6f3414uu.html"
MODEL = normalize_model("RB38C676ES9/UA", "Samsung")


def client() -> FixtureFetchClient:
    return fixture_client(
        DOMAIN,
        {
            PRODUCT_URL: "product_rb38c676es9.html.gz",
            WASHER_URL: "product_ew6f3414uu.html.gz",
            search_url("RB38C676ES9"): "search_rb38c676es9.json.gz",
            search_url("F2J3WS2W"): "search_f2j3ws2w.json.gz",
        },
    )


def test_product_request_and_product_urls() -> None:
    request = ADAPTER.product_request(PRODUCT_URL)
    assert request.url == PRODUCT_URL
    assert request.max_level is None
    assert ADAPTER.is_product_url(PRODUCT_URL)
    assert ADAPTER.is_product_url(WASHER_URL)
    assert not ADAPTER.is_product_url("https://www.foxtrot.com.ua/uk/shop/holodilniki.html")
    assert not ADAPTER.is_product_url("https://www.foxtrot.com.ua/uk/shop/holodilniki_no-frost.html")
    assert search_url("RB38T600FSA/UA") == (
        "https://foxtrot-api.evinent.site/api/search/autocomplete/11/1/RB38T600FSA%2FUA/true"
    )


async def test_extract_reads_spec_table_offer_and_reviews() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(PRODUCT_URL))
    record = await ADAPTER.extract(PRODUCT_URL, page, fetch)
    assert record is not None
    assert record.extractor == "adapter:foxtrot:css"
    assert record.title == "Холодильник SAMSUNG RB38C676ES9/UA"
    assert record.brand == "SAMSUNG"
    assert record.model_strings == []
    assert record.gtins == ["8806095545851"]
    assert "Холодильники" in record.breadcrumbs
    specs = {s.label: s for s in record.specs}
    assert specs["Загальнокорисний об'єм"].value == "385 л"
    assert specs["Рівень шуму"].value == "35 дБ"
    assert specs["Висота"].group == "Розміри та вага"
    assert specs["Клас енергоспоживання"].value == "A+"
    offer = record.offers[0]
    assert offer.price == Decimal("32299")
    assert offer.availability == Availability.IN_STOCK
    assert offer.shop == "Foxtrot"
    assert record.rating_value == 4.0
    assert record.rating_count == 74
    assert len(record.reviews) == 6
    first = record.reviews[0]
    assert first.published_at == datetime(2026, 8, 14, tzinfo=UTC)
    assert first.rating == 4.0
    assert any("Переваги:" in r.text for r in record.reviews)
    assert all("&#x27;" not in r.text for r in record.reviews)
    assert all("Руслана" not in r.text and "Иван" not in r.text for r in record.reviews)
    assert all("Яка країна-виробник" not in r.text for r in record.reviews)
    decision = decide_identity(
        MODEL,
        CandidateEvidence(
            url=PRODUCT_URL, brand=record.brand, title=record.title, page_text=record.page_text
        ),
    )
    assert decision.accepted


async def test_extract_washer() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is not None
    specs = {s.label: s.value for s in record.specs}
    assert specs["Максимальне завантаження"] == "10 кг"
    assert specs["Кількість обертів"] == "1400 об./хв."
    assert record.offers[0].price == Decimal("24299")


async def test_extract_falls_back_without_spec_table() -> None:
    fetch = FixtureFetchClient({PRODUCT_URL: "<html><body><h1>Щось</h1></body></html>"})
    page = await fetch.fetch(ADAPTER.product_request(PRODUCT_URL))
    record = await ADAPTER.extract(PRODUCT_URL, page, fetch)
    assert record is None or record.extractor != "adapter:foxtrot:css"


async def test_search_keeps_only_matching_titles() -> None:
    fetch = client()
    hits = await ADAPTER.search(MODEL, Intent.OFFERS, fetch)
    assert fetch.requests[0].url == search_url("RB38C676ES9")
    assert [h.url for h in hits] == [PRODUCT_URL]
    assert hits[0].price == Decimal("32299")
    assert await ADAPTER.search(normalize_model("F2J3WS2W", "LG"), Intent.OFFERS, fetch) == []


async def test_keyword_search_reads_listing_cards() -> None:
    fetch = fixture_client(DOMAIN, {keyword_url("пральна машина"): "keyword_pralna_mashyna.html.gz"})
    listings = await ADAPTER.keyword_search("пральна машина", fetch, 20)
    assert len(fetch.requests) == 1
    assert len(listings) == 20
    assert all(item.url.startswith("https://www.foxtrot.com.ua/uk/shop/") for item in listings)
    assert all(item.domain == DOMAIN and item.shop == "Foxtrot" and item.price for item in listings)
    hisense = next(
        item for item in listings if item.title == "Пральна машина HISENSE WF3S7021BW/UA (WF3S7021BW)"
    )
    assert hisense.url == "https://www.foxtrot.com.ua/uk/shop/stiralniye-mashiniy-hisense-wf3s7021bwua.html"
    assert hisense.price == Decimal("16999")
    assert hisense.availability == Availability.IN_STOCK
    assert hisense.condition == "new"
    assert (hisense.rating, hisense.rating_count) == (4.9, 38)
    assert hisense.old_price == Decimal("18799")
    assert hisense.details == "безкоштовна доставка"


async def test_keyword_search_falls_back_to_autocomplete() -> None:
    fetch = client()
    listings = await ADAPTER.keyword_search("RB38C676ES9", fetch, 20)
    assert [r.url for r in fetch.requests] == [keyword_url("RB38C676ES9"), search_url("RB38C676ES9")]
    assert len(listings) > 3
    assert listings[0].url == PRODUCT_URL
    assert listings[0].title == "Холодильник SAMSUNG RB38C676ES9/UA"
    assert listings[0].price == Decimal("32299")
    assert listings[0].availability == Availability.IN_STOCK
    assert listings[0].old_price == Decimal("34899")
