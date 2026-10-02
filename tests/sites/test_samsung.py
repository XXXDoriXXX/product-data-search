from datetime import UTC, datetime
from decimal import Decimal

from picklens.domain import Availability, FetchRequest, FetchResult, Intent
from picklens.identity.matcher import CandidateEvidence, decide_identity
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.sites.adapters.samsung import ADAPTER, card_url, model_codes
from tests.sites.helpers import fixture_client, fixture_text

DOMAIN = "samsung.com"
FRIDGE_URL = "https://www.samsung.com/ua/refrigerators/bottom-mount-freezer/bottom-mount-freezer-with-smartthings-ai-energy-mo-385l-refined-inox-rb38c676es9-ua/"
WASHER_URL = "https://www.samsung.com/ua/washers-and-dryers/washing-machines/ww5100f-front-loading-grade-a-energy-efficiency-ai-ecobubble-bubble-shot-8kg-white-ww80fg5l32aele/"
FRIDGE = normalize_model("RB38C676ES9", "Samsung")
WASHER = normalize_model("WW80FG5L32AE", "Samsung")
RETIRED = normalize_model("RB38T600FSA/UA", "Samsung")


def client() -> FixtureFetchClient:
    return fixture_client(
        DOMAIN,
        {
            FRIDGE_URL: "product_rb38c676es9-ua.html.gz",
            WASHER_URL: "product_ww80fg5l32aele.html.gz",
            card_url(model_codes(FRIDGE)): "card_rb38c676es9.json.gz",
            card_url(model_codes(WASHER)): "card_ww80fg5l32ae.json.gz",
            card_url(model_codes(RETIRED)): "card_rb38t600fsa-ua.json.gz",
        },
    )


def test_is_product_url_accepts_appliance_pages_only() -> None:
    assert ADAPTER.is_product_url(FRIDGE_URL)
    assert ADAPTER.is_product_url(WASHER_URL)
    assert ADAPTER.is_product_url(
        "https://www.samsung.com/ua/refrigerators/bottom-mount-freezer/rb6000d-462l-black-doi-rb50dg601eb1ua/"
    )
    assert not ADAPTER.is_product_url("https://www.samsung.com/ua/refrigerators/all-refrigerators/")
    assert not ADAPTER.is_product_url("https://www.samsung.com/ua/dishwashers/45-cm/")
    assert not ADAPTER.is_product_url("https://www.samsung.com/ua/support/model/RB38T600FSA/UA/")
    assert not ADAPTER.is_product_url("https://www.samsung.com/ua/smartphones/galaxy-s24/buy/")
    assert not ADAPTER.is_product_url(
        "https://www.samsung.com/uk/refrigerators/fridge-freezers/x-rb38c676es9-eu/"
    )


def test_model_codes_try_market_suffixes_only_without_explicit_suffix() -> None:
    assert model_codes(RETIRED) == ["RB38T600FSA/UA"]
    assert model_codes(FRIDGE)[:2] == ["RB38C676ES9/UA", "RB38C676ES9UA"]
    assert "modelList=RB38T600FSA%2FUA&" in card_url(model_codes(RETIRED))


async def test_extract_fridge_specs_offer_and_reviews() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(FRIDGE_URL))
    record = await ADAPTER.extract(FRIDGE_URL, page, fetch)
    assert record is not None
    assert record.extractor == "adapter:samsung:css"
    assert record.title == "Холодильник Samsung RB38C676ES9/UA, 385л"
    assert record.brand == "Samsung"
    assert record.model_strings == ["RB38C676ES9/UA"]
    assert record.gtins == []
    assert record.breadcrumbs[:4] == ["Home", "Побутова техніка", "Холодильники", "Морозильник знизу"]
    specs = {s.label: s for s in record.specs}
    assert specs["Корисний об'єм (л)"].value == "390 л"
    assert specs["Корисний об'єм (л)"].group == "Ємність"
    assert specs["Корисний об'єм морозильної камери (л)"].value == "114 л"
    assert specs["Висота разом з петлями (мм)"].value == "2030 мм"
    assert specs["Глибина без урахування ручки (мм)"].value == "658 мм"
    assert specs["Клас енергоефективності"].value == "E"
    assert specs["Клас енергоефективності"].group == "Характеристики"
    assert specs["Споживання енергії (кВт-год/рік)"].value == "264 kWh/year"
    assert specs["Рівень шуму (дБА)"].value == "35 dBA"
    assert len(record.specs) == 44
    offer = record.offers[0]
    assert offer.price == Decimal("32299")
    assert offer.availability == Availability.OUT_OF_STOCK
    assert offer.shop == "Samsung Україна"
    assert record.rating_value == 4.9
    assert record.rating_count == 9
    assert len(record.reviews) == 9
    assert record.reviews[0].text.startswith("Раджу до покупки\nЗагалом холодильником дуже задоволений.")
    assert record.reviews[0].rating == 5.0
    assert record.reviews[0].published_at == datetime(2026, 9, 1, 16, 49, 24, tzinfo=UTC)
    assert all("BLACK" not in r.text and "Shum" not in r.text for r in record.reviews)
    assert "RB38C676ES9/UA" in record.page_text
    assert "Клас енергоефективності: E" in record.page_text
    decision = decide_identity(
        FRIDGE,
        CandidateEvidence(url=FRIDGE_URL, brand=record.brand, title=record.title, page_text=record.page_text),
    )
    assert decision.accepted


async def test_extract_washer_specs() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is not None
    assert record.title == "Пральна машина Samsung WW80FG5L32AELE Біла, 8 кг"
    assert record.model_strings == ["WW80FG5L32AELE"]
    specs = {s.label: s.value for s in record.specs}
    assert specs["Завантаження для прання (кг)"] == "8.0 кг"
    assert specs["Клас енергоефективності"] == "A"
    assert specs["Чистий розмір (ШхВхГ)"] == "600 x 850 x 470 мм"
    assert specs["Швидкість обертання"] == "1200 rpm"
    assert specs["Рівень шуму (віджим)"] == "72 дБ"
    assert record.breadcrumbs[-1] == "Пральна машина 8 кг з AI Ecobubble та Wi-Fi AI Ecobubble Wi-Fi"
    assert record.offers[0].price == Decimal("22999")
    assert record.offers[0].availability == Availability.IN_STOCK


async def test_extract_rejects_redirect_to_category() -> None:
    page = FetchResult(
        url=FRIDGE_URL,
        final_url="https://www.samsung.com/ua/refrigerators/all-refrigerators/",
        status=200,
        body=fixture_text(DOMAIN, "product_rb38c676es9-ua.html.gz"),
        level=1,
        fetched_at=datetime.now(UTC),
    )
    assert await ADAPTER.extract(FRIDGE_URL, page, FixtureFetchClient()) is None


async def test_extract_falls_back_to_generic_without_spec_block() -> None:
    url = "https://www.samsung.com/ua/support/model/RB38T600FSA/UA/"
    fetch = FixtureFetchClient({url: "<html><head><title>Холодильник RB38T600FSA/UA</title></head></html>"})
    page = await fetch.fetch(FetchRequest(url=url))
    record = await ADAPTER.extract(url, page, fetch)
    assert record is not None
    assert record.extractor != "adapter:samsung:css"


async def test_search_keeps_only_the_requested_model_from_the_family() -> None:
    fetch = client()
    hits = await ADAPTER.search(FRIDGE, Intent.SPECS, fetch)
    assert [r.url for r in fetch.requests] == [card_url(model_codes(FRIDGE))]
    assert fetch.requests[0].max_level == 1
    assert [h.url for h in hits] == [FRIDGE_URL]
    assert hits[0].title.endswith("RB38C676ES9/UA")
    assert hits[0].price == Decimal("32299")
    assert hits[0].provider == "site:samsung.com"


async def test_search_finds_glued_market_suffix() -> None:
    hits = await ADAPTER.search(WASHER, Intent.ALL, client())
    assert [h.url for h in hits] == [WASHER_URL]
    assert hits[0].price == Decimal("22999")


async def test_search_returns_nothing_for_retired_model() -> None:
    assert await ADAPTER.search(RETIRED, Intent.SPECS, client()) == []
