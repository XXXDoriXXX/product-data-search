from datetime import UTC, datetime
from decimal import Decimal

from picklens.domain import Availability, FetchRequest, Intent
from picklens.identity.matcher import CandidateEvidence, decide_identity
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.sites.adapters.allo import ADAPTER, search_url
from tests.sites.helpers import fixture_client

DOMAIN = "allo.ua"
FRIDGE_URL = "https://allo.ua/ua/holodilniki/holodil-nik-samsung-rb38c676es9-ua.html"
MARKETPLACE_URL = "https://allo.ua/ua/stiralnye-mashiny/stiral-naja-mashina-lg-f2j3ws2w-1-26502531.html"
MODEL = normalize_model("RB38C676ES9/UA", "Samsung")


def client() -> FixtureFetchClient:
    return fixture_client(
        DOMAIN,
        {
            FRIDGE_URL: "product_samsung-rb38c676es9-ua.html.gz",
            MARKETPLACE_URL: "product_lg-f2j3ws2w-26502531.html.gz",
            search_url("RB38C676ES9"): "search_rb38c676es9.html.gz",
        },
    )


def test_product_request_maps_to_ukrainian_page() -> None:
    russian = "https://allo.ua/ru/holodilniki/holodil-nik-samsung-rb38c676es9-ua.html?utm_source=x"
    assert ADAPTER.product_request(russian).url == FRIDGE_URL
    assert ADAPTER.product_request(FRIDGE_URL).url == FRIDGE_URL
    assert ADAPTER.is_product_url(FRIDGE_URL)
    assert ADAPTER.is_product_url(russian)
    assert not ADAPTER.is_product_url("https://allo.ua/ua/holodilniki/")
    assert not ADAPTER.is_product_url("https://allo.ua/ua/holodilniki/proizvoditel-samsung/")
    assert not ADAPTER.is_product_url("https://allo.ua/ua/catalogsearch/result/?q=RB38C676ES9")
    assert not ADAPTER.is_product_url("https://allo.ua/ua/about.html")


async def test_extract_reads_specs_price_and_reviews_from_state() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(FRIDGE_URL))
    record = await ADAPTER.extract(FRIDGE_URL, page, fetch)
    assert record is not None
    assert record.extractor == "adapter:allo:json"
    assert record.title == "Холодильник Samsung RB38C676ES9/UA"
    assert record.brand == "Samsung"
    assert record.model_strings == []
    assert record.breadcrumbs[1:4] == ["Побутова техніка", "Великопобутова техніка", "Холодильники"]
    specs = {s.label: s for s in record.specs}
    assert specs["Загальний об'єм (корисний)"].value == "385 л"
    assert specs["Загальний об'єм (корисний)"].group == "Основні"
    assert specs["Висота, см"].value == "203 см"
    assert specs["Рівень шуму, дб"].value == "37 дБ"
    assert "Лоток для яєць" in specs["Додаткове оснащення"].value
    offer = record.offers[0]
    assert offer.price == Decimal("32299")
    assert offer.availability == Availability.IN_STOCK
    assert offer.shop == "ALLO"
    assert offer.url == FRIDGE_URL
    assert record.rating_value == 4.5
    assert record.rating_count == 16
    assert len(record.reviews) == 3
    review = record.reviews[0]
    assert review.text.startswith("Хороший холодильник.")
    assert "Переваги: тихий" in review.text
    assert review.rating == 5.0
    assert review.published_at == datetime(2026, 5, 18, tzinfo=UTC)
    assert all("Оксана" not in r.text and "Сергій" not in r.text for r in record.reviews)
    decision = decide_identity(
        MODEL,
        CandidateEvidence(url=FRIDGE_URL, brand=record.brand, title=record.title, page_text=record.page_text),
    )
    assert decision.accepted


async def test_extract_marks_marketplace_seller_out_of_stock() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(MARKETPLACE_URL))
    record = await ADAPTER.extract(MARKETPLACE_URL, page, fetch)
    assert record is not None
    assert record.title == "Пральна машина LG F2J3WS2W"
    specs = {s.label: s.value for s in record.specs}
    assert specs["Максимальна швидкість відтискання"] == "1200 об/хв"
    offer = record.offers[0]
    assert offer.shop == "thm"
    assert offer.price is None
    assert offer.availability == Availability.OUT_OF_STOCK
    assert record.reviews == []


async def test_extract_falls_back_to_generic_without_state() -> None:
    fetch = FixtureFetchClient({FRIDGE_URL: "<html><head><title>Allo</title></head><body></body></html>"})
    page = await fetch.fetch(FetchRequest(url=FRIDGE_URL))
    record = await ADAPTER.extract(FRIDGE_URL, page, fetch)
    assert record is not None
    assert record.extractor != "adapter:allo:json"


async def test_search_reads_ssr_product_list() -> None:
    fetch = client()
    hits = await ADAPTER.search(MODEL, Intent.OFFERS, fetch)
    assert [r.url for r in fetch.requests] == [search_url("RB38C676ES9")]
    assert [h.url for h in hits] == [
        FRIDGE_URL,
        "https://allo.ua/ua/holodilniki/holodil-nik-samsung-rb38c676es9-ua-1-27267684.html",
    ]
    assert hits[0].price == Decimal("32299")
    assert all("RB38C676ES9" in h.title.upper() for h in hits)


async def test_search_drops_results_without_the_model() -> None:
    other = normalize_model("RB38C679ES9", "Samsung")
    fetch = fixture_client(DOMAIN, {search_url("RB38C679ES9"): "search_rb38c676es9.html.gz"})
    assert await ADAPTER.search(other, Intent.SPECS, fetch) == []
