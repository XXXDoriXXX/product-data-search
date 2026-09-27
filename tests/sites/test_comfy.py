from datetime import UTC, datetime
from decimal import Decimal

from pds.domain import Availability, Intent
from pds.identity.matcher import CandidateEvidence, decide_identity
from pds.identity.normalizer import normalize_model
from pds.mocks import FixtureFetchClient
from pds.sites.adapters.comfy import ADAPTER, search_url
from tests.sites.helpers import fixture_client

DOMAIN = "comfy.ua"
PRODUCT_URL = "https://comfy.ua/ua/holodil-nik-samsung-rb38t600fsa-ua.html"
IN_STOCK_URL = "https://comfy.ua/ua/holodil-nik-samsung-rb38c600es9-ua.html"
MODEL = normalize_model("RB38T600FSA/UA", "Samsung")
WASHER = normalize_model("F2J3WS2W", "LG")


def client() -> FixtureFetchClient:
    return fixture_client(
        DOMAIN,
        {
            PRODUCT_URL: "product_rb38t600fsa.html.gz",
            IN_STOCK_URL: "product_rb38c600es9.html.gz",
            search_url("RB38T600FSA"): "search_rb38t600fsa.json.gz",
            search_url("F2J3WS2W"): "search_f2j3ws2w.json.gz",
        },
    )


def test_product_request_and_product_urls() -> None:
    request = ADAPTER.product_request(PRODUCT_URL)
    assert request.url == PRODUCT_URL
    assert request.max_level == 1
    assert ADAPTER.is_product_url(PRODUCT_URL)
    assert ADAPTER.is_product_url("https://comfy.ua/stiral-naja-mashina-lg-f2j3ws2w.html")
    assert not ADAPTER.is_product_url("https://comfy.ua/ua/refrigerator/")
    assert not ADAPTER.is_product_url("https://comfy.ua/ua/exchange-and-returns.html")


async def test_extract_reads_initial_state() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(PRODUCT_URL))
    record = await ADAPTER.extract(PRODUCT_URL, page, fetch)
    assert record is not None
    assert record.extractor == "adapter:comfy:json"
    assert record.title == "Холодильник Samsung RB38T600FSA/UA"
    assert record.brand == "Samsung"
    assert record.model_strings == ["RB38T600FSA/UA"]
    assert record.gtins == ["8806092936232"]
    assert record.breadcrumbs[2] == "Холодильники"
    specs = {s.label: s.value for s in record.specs}
    assert specs["Загальний корисний об'єм холодильника"] == "385 л"
    assert specs["Клас енергоспоживання"] == "A+"
    assert all(not s.value.startswith("http") for s in record.specs)
    offer = record.offers[0]
    assert offer.price == Decimal("28699")
    assert offer.availability == Availability.OUT_OF_STOCK
    assert offer.shop == "Comfy"
    assert offer.condition == "new"
    assert record.rating_value == 4.5
    assert record.rating_count == 196
    assert len(record.reviews) == 5
    assert record.reviews[0].rating == 5.0
    assert record.reviews[0].published_at == datetime(2026, 7, 27, 6, 57, 27, tzinfo=UTC)
    assert "Переваги: Дизайн" in record.reviews[0].text
    assert all("Анастасія" not in r.text for r in record.reviews)
    decision = decide_identity(
        MODEL,
        CandidateEvidence(
            url=PRODUCT_URL, brand=record.brand, title=record.title, page_text=record.page_text
        ),
    )
    assert decision.accepted


async def test_extract_in_stock_uses_special_price() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(IN_STOCK_URL))
    record = await ADAPTER.extract(IN_STOCK_URL, page, fetch)
    assert record is not None
    offer = record.offers[0]
    assert offer.price == Decimal("26999")
    assert offer.availability == Availability.IN_STOCK
    assert any(r.rating == 3.0 for r in record.reviews)


async def test_extract_falls_back_to_generic_without_state() -> None:
    fetch = FixtureFetchClient({PRODUCT_URL: "<html><head><title>x</title></head><body></body></html>"})
    page = await fetch.fetch(ADAPTER.product_request(PRODUCT_URL))
    record = await ADAPTER.extract(PRODUCT_URL, page, fetch)
    assert record is None or record.extractor != "adapter:comfy:json"


async def test_search_keeps_only_matching_titles() -> None:
    fetch = client()
    hits = await ADAPTER.search(MODEL, Intent.OFFERS, fetch)
    assert fetch.requests[0].url == search_url("RB38T600FSA")
    assert hits[0].url == PRODUCT_URL
    assert hits[0].price == Decimal("28699")
    assert all("RB38T600FSA" in h.title for h in hits)
    washers = await ADAPTER.search(WASHER, Intent.OFFERS, fetch)
    titles = [h.title for h in washers]
    assert "Пральна машина LG F2J3WS2W" in titles
    assert all("F2J3WS8W" not in t for t in titles)
    assert len(washers) <= 10
