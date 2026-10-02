from datetime import UTC, datetime
from decimal import Decimal

from picklens.domain import Availability, Intent
from picklens.identity.matcher import CandidateEvidence, decide_identity
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.sites.adapters.epicentrk import ADAPTER, is_not_new, nuxt_state, search_url
from tests.sites.helpers import fixture_text

DOMAIN = "epicentrk.ua"
WASHER_URL = "https://epicentrk.ua/ua/shop/stiralnaya-mashina-lg-f2j3ws2w.html"
INDESIT_URL = "https://epicentrk.ua/ua/shop/stiralnaya-mashina-indesit-stiralnaya-mashina-indesit-omtwse-61051-wk-ua.html"
PART_URL = (
    "https://epicentrk.ua/ua/shop/mplc-usil-nuvac-dverej-niznij-00704396-dla-posudomijnih-masin-bosch-540-mm"
    "-00000045480-1f09e34b-55e4-60dc-8a6e-87f7d3d7d392.html"
)
WASHER = normalize_model("F2J3WS2W", "LG")
INDESIT = normalize_model("OMTWSE 61051 WK UA", "Indesit")


def client() -> FixtureFetchClient:
    return FixtureFetchClient(
        {
            WASHER_URL: fixture_text(DOMAIN, "product_f2j3ws2w.html.gz"),
            INDESIT_URL: fixture_text(DOMAIN, "product_omtwse61051wk.html.gz"),
            PART_URL: fixture_text(DOMAIN, "product_mplc_door_seal.html.gz"),
            search_url("F2J3WS2W"): fixture_text(DOMAIN, "product_f2j3ws2w.html.gz"),
            search_url("RB38T676FB1"): fixture_text(DOMAIN, "search_rb38t676fb1.html.gz"),
            search_url("SMS4HVI33E"): fixture_text(DOMAIN, "search_sms4hvi33e.html.gz"),
        }
    )


def test_product_urls_and_request() -> None:
    assert ADAPTER.is_product_url(WASHER_URL)
    assert ADAPTER.is_product_url("https://epicentrk.ua/shop/stiralnaya-mashina-lg-f2j3ws2w.html")
    assert not ADAPTER.is_product_url("https://epicentrk.ua/ua/shop/stiralnye-mashiny/")
    assert not ADAPTER.is_product_url(search_url("F2J3WS2W"))
    request = ADAPTER.product_request(WASHER_URL)
    assert request.url == WASHER_URL
    assert request.max_level == 1


def test_nuxt_state_resolves_function_arguments_and_assignments() -> None:
    body = (
        '<script>window.__NUXT__=(function(a,b,c){c[0]={name:"x\\u002Fy",n:.5};'
        "return {s:{list:c,flag:b,empty:a,arr:Array(2),neg:-3}}}(null,true,[]));</script>"
    )
    state = nuxt_state(body)
    assert state == {
        "s": {
            "list": [{"name": "x/y", "n": 0.5}],
            "flag": True,
            "empty": None,
            "arr": [None, None],
            "neg": -3,
        }
    }
    assert nuxt_state("<html></html>") is None
    assert nuxt_state("window.__NUXT__=(function(a){return {x:a}}(") is None


async def test_extract_in_stock_product_from_nuxt_state() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(INDESIT_URL))
    record = await ADAPTER.extract(INDESIT_URL, page, fetch)
    assert record is not None
    assert len(fetch.requests) == 1
    assert record.extractor == "adapter:epicentrk:json"
    assert record.title == "Пральна машина Indesit OMTWSE 61051 WK UA"
    assert record.brand == "Indesit"
    assert record.model_strings == []
    assert record.gtins == []
    assert record.breadcrumbs[-3:-1] == ["Пральні машини", "Indesit"]
    specs = {s.label: s for s in record.specs}
    assert specs["Завантаження білизни (max)"].value == "6 кг"
    assert specs["Швидкість віджимання (max)"].value == "1000 об./хв"
    assert specs["Глибина"].value == "42,5 см"
    assert specs["Глибина"].group == "Розмір та вага"
    assert specs["Розмір (ВхШхГ)"].value == "85x59.5x42.5 см"
    assert specs["Клас енергоспоживання"].value == "A+++"
    assert specs["Кількість програм"].value == "16"
    assert specs["Функції прання"].value.startswith("видалення плям, вiдстрочений пуск")
    offer = record.offers[0]
    assert offer.price == Decimal("13999")
    assert offer.availability == Availability.IN_STOCK
    assert offer.shop == "Епіцентр К"
    assert offer.condition == "new"
    assert record.rating_value == 4.3
    assert record.rating_count == 28
    assert len(record.reviews) == 3
    assert record.reviews[1].rating == 4.0
    assert record.reviews[1].published_at == datetime(2025, 12, 22, tzinfo=UTC)
    assert "Недоліки: поганий матеріал" in record.reviews[1].text
    assert "Глибина: 42,5 см" in record.page_text
    decision = decide_identity(
        INDESIT,
        CandidateEvidence(
            url=INDESIT_URL, brand=record.brand, title=record.title, page_text=record.page_text
        ),
    )
    assert decision.accepted


async def test_extract_out_of_stock_product_keeps_status_without_price() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is not None
    offer = record.offers[0]
    assert offer.price is None
    assert offer.availability == Availability.OUT_OF_STOCK
    specs = {s.label: s.value for s in record.specs}
    assert specs["Завантаження білизни (max)"] == "6,5 кг"
    assert specs["Швидкість віджимання (max)"] == "1200 об./хв"
    assert record.rating_value == 4.8
    assert record.rating_count == 4
    assert [r.rating for r in record.reviews] == [4.0, 5.0, 5.0]
    assert all("Назар" not in r.text and "Епіцентр К" not in r.text for r in record.reviews)


async def test_extract_marketplace_seller_and_placeholder_brand() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(PART_URL))
    record = await ADAPTER.extract(PART_URL, page, fetch)
    assert record is not None
    assert record.brand is None
    offer = record.offers[0]
    assert offer.shop == "CleverGear"
    assert offer.price == Decimal("1325")
    assert offer.availability == Availability.IN_STOCK


async def test_extract_falls_back_without_state() -> None:
    fetch = FixtureFetchClient({WASHER_URL: "<html><body><h1>x</h1></body></html>"})
    page = await fetch.fetch(ADAPTER.product_request(WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is None or record.extractor != "adapter:epicentrk:json"


async def test_search_follows_redirect_to_product_card() -> None:
    fetch = client()
    hits = await ADAPTER.search(WASHER, Intent.SPECS, fetch)
    assert fetch.requests[0].url == "https://epicentrk.ua/ua/search/?q=F2J3WS2W"
    assert [h.url for h in hits] == [WASHER_URL]
    assert hits[0].title == "Пральна машина LG F2J3WS2W"
    assert hits[0].price is None


async def test_search_listing_keeps_only_matching_titles() -> None:
    fetch = client()
    hits = await ADAPTER.search(normalize_model("RB38T676FB1/UA", "Samsung"), Intent.OFFERS, fetch)
    assert [h.url for h in hits] == [
        "https://epicentrk.ua/ua/shop/vitryna-kholodylnyk-samsung-rb38t676fb1-ua.html",
        "https://epicentrk.ua/ua/shop/kholodilnik-samsung-rb38t676fb1-ua.html",
    ]
    assert hits[0].provider == "site:epicentrk.ua"
    assert is_not_new(hits[0].title)
    assert not is_not_new(hits[1].title)
    assert await ADAPTER.search(normalize_model("SMS4HVI33E", "Bosch"), Intent.OFFERS, fetch) == []
    assert await ADAPTER.search(normalize_model("EW6SN406WI", "Electrolux"), Intent.OFFERS, fetch) == []


async def test_keyword_search_returns_all_category_listings() -> None:
    fetch = FixtureFetchClient(
        {search_url("крісло офісне"): fixture_text(DOMAIN, "keyword_office_chair.html.gz")}
    )
    listings = await ADAPTER.keyword_search("крісло офісне", fetch, 100)
    assert fetch.requests[0].max_level == 1
    assert len(listings) == 60
    assert all(
        item.url.startswith("https://epicentrk.ua/ua/shop/") and item.domain == DOMAIN for item in listings
    )
    assert all(item.price is not None for item in listings)
    first = listings[0]
    assert first.title == "Крісло офісне Центр Меблів Дороті сірий"
    assert first.url == "https://epicentrk.ua/ua/shop/krislo-ofisne-tsentr-mebliv-doroti-siryi.html"
    assert first.shop == "Епіцентр К"
    assert first.price == Decimal("2130")
    assert first.availability == Availability.IN_STOCK
    assert first.details.startswith("Бренд: Центр Меблів; Вид: операторське крісло")
    marketplace = next(item for item in listings if "Bonro B810" in item.title)
    assert marketplace.shop == "Маркетплейс Епіцентр К"
    assert marketplace.details.startswith("Бренд: Bonro")
    assert (marketplace.rating, marketplace.rating_count) == (3.8, 4)
    assert len(await ADAPTER.keyword_search("крісло офісне", fetch, 20)) == 20


async def test_keyword_search_marks_showcase_items_and_follows_product_redirect() -> None:
    fetch = client()
    listings = await ADAPTER.keyword_search("RB38T676FB1", fetch, 20)
    showcase = next(
        item for item in listings if item.url.endswith("vitryna-kholodylnyk-samsung-rb38t676fb1-ua.html")
    )
    assert showcase.condition == "used"
    single = await ADAPTER.keyword_search("F2J3WS2W", fetch, 20)
    assert [(item.url, item.title) for item in single] == [(WASHER_URL, "Пральна машина LG F2J3WS2W")]
    assert single[0].availability == Availability.OUT_OF_STOCK
