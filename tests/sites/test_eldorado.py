from datetime import UTC, datetime
from decimal import Decimal

from picklens.domain import Availability, Intent
from picklens.identity.matcher import CandidateEvidence, decide_identity
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.sites.adapters.eldorado import ADAPTER, comments_url, parse_state, search_url
from tests.sites.helpers import fixture_text

DOMAIN = "eldorado.ua"
WASHER_URL = "https://eldorado.ua/uk/pralna-mashina-f2-j3-ws2-w/p71289585/"
FRIDGE_URL = "https://eldorado.ua/uk/holodilnik-samsung-rb38c676es9ua/p71472928/"
WASHER = normalize_model("F2J3WS2W", "LG")
FRIDGE = normalize_model("RB38T600FSA/UA", "Samsung")


def client() -> FixtureFetchClient:
    return FixtureFetchClient(
        {
            WASHER_URL: fixture_text(DOMAIN, "product_f2j3ws2w.html.gz"),
            FRIDGE_URL: fixture_text(DOMAIN, "product_rb38c676es9.html.gz"),
            comments_url("1440821"): fixture_text(DOMAIN, "comments_1440821.json.gz"),
            search_url("RB38T600FSA"): fixture_text(DOMAIN, "search_rb38t600fsa.json.gz"),
            search_url("F2J3WS2W"): fixture_text(DOMAIN, "search_f2j3ws2w.json.gz"),
            search_url("SMS4HVI33E"): (404, fixture_text(DOMAIN, "search_sms4hvi33e.json.gz")),
        }
    )


def test_product_request_and_product_urls() -> None:
    request = ADAPTER.product_request(WASHER_URL)
    assert request.url == WASHER_URL
    assert ADAPTER.is_product_url(WASHER_URL)
    assert ADAPTER.is_product_url("https://eldorado.ua/holodilnik-samsung-rb38c676es9ua/p71472928/")
    assert not ADAPTER.is_product_url("https://eldorado.ua/uk/holodilniki/c1061560/")
    assert not ADAPTER.is_product_url("https://eldorado.ua/uk/search/?q=F2J3WS2W")


async def test_extract_reads_redux_state_and_comments_api() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is not None
    assert fetch.requests[-1].url == comments_url("1440821")
    assert record.extractor == "adapter:eldorado:json"
    assert record.title == "Пральна машина LG F2J3WS2W"
    assert record.brand == "LG"
    assert record.model_strings == []
    assert "Пральні машини" in record.breadcrumbs
    specs = {s.label: s for s in record.specs}
    assert specs["Максимальне завантаження"].value == "6.5 кг"
    assert specs["Максимальна швидкість віджиму"].value == "1200 об/хв"
    assert specs["Глибина"].value == "440 мм"
    assert specs["Глибина"].group == "Габарити і гарантія"
    offer = record.offers[0]
    assert offer.price is None
    assert offer.availability == Availability.OUT_OF_STOCK
    assert offer.shop == "Eldorado"
    assert record.rating_value == 4.97
    assert record.rating_count == 64
    assert len(record.reviews) == 10
    assert record.reviews[0].rating == 5.0
    assert record.reviews[0].published_at == datetime(2021, 12, 23, 18, 37, 44, tzinfo=UTC)
    assert "Переваги: Якісна" in record.reviews[0].text
    assert all("Марина" not in r.text for r in record.reviews)
    decision = decide_identity(
        WASHER,
        CandidateEvidence(url=WASHER_URL, brand=record.brand, title=record.title, page_text=record.page_text),
    )
    assert decision.accepted


async def test_extract_in_stock_product_without_reviews() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(FRIDGE_URL))
    record = await ADAPTER.extract(FRIDGE_URL, page, fetch)
    assert record is not None
    assert len(fetch.requests) == 1
    offer = record.offers[0]
    assert offer.price == Decimal("32299")
    assert offer.availability == Availability.IN_STOCK
    specs = {s.label: s.value for s in record.specs}
    assert specs["Корисний об'єм загальний"] == "385 л"
    assert specs["Рівень шуму"] == "37 Дб"
    assert specs["Кліматичний клас"].startswith("SN (+10°С до +32°С), N (+16°С до +32°С)")
    assert record.reviews == []


async def test_extract_falls_back_without_state() -> None:
    fetch = FixtureFetchClient({WASHER_URL: "<html><body><h1>x</h1></body></html>"})
    page = await fetch.fetch(ADAPTER.product_request(WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is None or record.extractor != "adapter:eldorado:json"


async def test_search_keeps_only_matching_titles() -> None:
    fetch = client()
    hits = await ADAPTER.search(FRIDGE, Intent.OFFERS, fetch)
    assert fetch.requests[0].url == search_url("RB38T600FSA")
    assert [h.title for h in hits] == ["Холодильник SAMSUNG RB38T600FSA/UA"]
    assert hits[0].url == "https://eldorado.ua/uk/holodilinik-samsung-rb38-t600-fsaua/p71381273/"
    washers = await ADAPTER.search(WASHER, Intent.OFFERS, fetch)
    assert [h.url for h in washers] == [WASHER_URL]
    assert await ADAPTER.search(normalize_model("SMS4HVI33E", "Bosch"), Intent.OFFERS, fetch) == []


async def test_keyword_search_maps_collection_to_listings() -> None:
    fetch = FixtureFetchClient(
        {search_url("пральна машина", 20): fixture_text(DOMAIN, "keyword_pralna_mashyna.json.gz")}
    )
    listings = await ADAPTER.keyword_search("пральна машина", fetch, 20)
    assert len(listings) == 20
    assert all(item.url.startswith("https://eldorado.ua/uk/") for item in listings)
    assert all(item.domain == DOMAIN and item.shop == "Eldorado" and item.price for item in listings)
    electrolux = next(item for item in listings if item.title == "Пральна машина ELECTROLUX EWS6426WU")
    assert electrolux.url == "https://eldorado.ua/uk/stiralnaya-mashina-electrolux-ews6426wu/p71480313/"
    assert electrolux.price == Decimal("16299")
    assert electrolux.availability == Availability.IN_STOCK
    assert electrolux.condition == "new"
    assert electrolux.details == "6кг/1200об/хв/14/інверторний/378мм"
    assert electrolux.old_price == Decimal("17299")
    whirlpool = next(item for item in listings if item.title == "Пральна машина WHIRLPOOL WRSB 7259 WB UA")
    assert (whirlpool.rating, whirlpool.rating_count) == (5.0, 8)
    assert len(await ADAPTER.keyword_search("пральна машина", fetch, 5)) == 5


def test_discounted_product_uses_current_price_not_the_crossed_out_one() -> None:
    state = {
        "reduxAsyncConnect": {
            "product": {
                "title_ua": "Пральна машина Electrolux EWS6426WU",
                "price": 16299,
                "price_discount": 17299,
                "sell_status": "available",
            }
        }
    }
    record = parse_state("https://eldorado.ua/uk/p/ews6426wu/", state, "<html></html>")
    assert record is not None
    assert record.offers[0].price == Decimal("16299")
