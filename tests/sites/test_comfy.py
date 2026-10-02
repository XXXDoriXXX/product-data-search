import json
from datetime import UTC, datetime
from decimal import Decimal

from picklens.domain import Availability, Intent
from picklens.identity.matcher import CandidateEvidence, decide_identity
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.sites.adapters.comfy import ADAPTER, keyword_url, search_url
from tests.sites.helpers import fixture_client, fixture_text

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


async def test_keyword_search_reads_search_page_state() -> None:
    fetch = fixture_client(DOMAIN, {keyword_url("пральна машина"): "keyword_pralna_mashyna.html.gz"})
    listings = await ADAPTER.keyword_search("пральна машина", fetch, 20)
    assert len(fetch.requests) == 1
    assert len(listings) == 20
    assert all(
        item.url.startswith("https://comfy.ua/ua/") and item.url.endswith(".html") for item in listings
    )
    assert all(item.domain == DOMAIN and item.shop == "Comfy" and item.price for item in listings)
    first = next(item for item in listings if item.title == "Пральна машина Samsung WW60A3120BE/LE")
    assert first.url == "https://comfy.ua/ua/pral-na-mashina-samsung-ww60a3120be-le.html"
    assert first.price == Decimal("16999")
    assert first.availability == Availability.IN_STOCK
    assert first.condition == "new"
    assert "Максимальне завантаження: 6 кг" in first.details
    assert (first.rating, first.rating_count) == (4.4, 67)
    assert "рейтинг" not in first.details
    discounted = [item for item in listings if item.old_price is not None]
    assert discounted
    assert all(item.price is not None and item.old_price > item.price for item in discounted)


async def test_keyword_search_reads_catalogsearch_list() -> None:
    state = {"catalogsearch": {"list": {"items": [{"name": "Пилосос X1", "urlPath": "pilosos-x1.html"}]}}}
    body = f"<script>window.__INITIAL_STATE__={json.dumps(state)}</script>"
    listings = await ADAPTER.keyword_search("пилосос", FixtureFetchClient({keyword_url("пилосос"): body}), 20)
    assert [(item.title, item.url, item.price) for item in listings] == [
        ("Пилосос X1", "https://comfy.ua/ua/pilosos-x1.html", None)
    ]


async def test_keyword_search_falls_back_to_autosuggest() -> None:
    fetch = FixtureFetchClient({search_url("LG F2J3WS2W"): fixture_text(DOMAIN, "search_f2j3ws2w.json.gz")})
    listings = await ADAPTER.keyword_search("LG F2J3WS2W", fetch, 20)
    assert [r.url for r in fetch.requests] == [keyword_url("LG F2J3WS2W"), search_url("LG F2J3WS2W")]
    assert len(listings) == 6
    assert listings[0].title == "Пральна машина LG F2J3WS2W"
    assert listings[0].price == Decimal("15499")
    assert listings[0].availability == Availability.OUT_OF_STOCK
    assert {item.condition for item in listings[1:4]} == {"used"}
