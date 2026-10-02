from decimal import Decimal

from picklens.domain import Availability, FetchRequest, Intent
from picklens.identity.matcher import CandidateEvidence, decide_identity
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.sites.adapters.electrolux import ADAPTER, occ_product_url
from tests.sites.helpers import fixture_client, fixture_text

DOMAIN = "electrolux.ua"
WASHER_URL = (
    "https://www.electrolux.ua/ua/laundry/laundry/washing-machines/compact-washing-machine/ews6426wu/"
)
MODEL = normalize_model("EWS6426WU", "Electrolux")


def client() -> FixtureFetchClient:
    return fixture_client(
        DOMAIN,
        {
            WASHER_URL: "product_ews6426wu.html.gz",
            occ_product_url("914342438"): "occ_product_914342438.json.gz",
        },
    )


def test_is_product_url() -> None:
    assert ADAPTER.is_product_url(WASHER_URL)
    assert ADAPTER.is_product_url("https://www.electrolux.ua/ua/kitchen/cooking/ovens/pizza-oven/lox8p87wz/")
    assert not ADAPTER.is_product_url("https://www.electrolux.ua/ua/laundry/laundry/washing-machines/")
    assert not ADAPTER.is_product_url(
        "https://www.electrolux.ua/ua/laundry/laundry/washing-machines/compact-washing-machine/"
    )
    assert not ADAPTER.is_product_url(
        "https://www.electrolux.ua/ua/laundry/laundry/accessories/descaler-200g/"
    )
    assert not ADAPTER.is_product_url("https://www.electrolux.ua/ua/local/promotions2/")
    assert not ADAPTER.is_product_url("https://www.electrolux.ua/ua/search/?q=EWS6426WU")
    assert not ADAPTER.is_product_url("https://www.moyo.ua/ua/laundry/laundry/washing-machines/x/ews6426wu/")


async def test_extract_reads_full_specifications_and_store_offer() -> None:
    fetch = client()
    page = await fetch.fetch(FetchRequest(url=WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is not None
    assert record.extractor == "adapter:electrolux:css"
    assert record.title == "PerfectCare 600 Компактна пральна машина з фронтальним завантаженням EWS6426WU"
    assert record.brand == "Electrolux"
    assert record.model_strings == ["EWS6426WU"]
    assert record.gtins == ["7333394128238"]
    assert record.breadcrumbs == ["Пральні машини", "Компактна"]
    specs = {s.label: s for s in record.specs}
    assert specs["Габарити (ВхШхГ), мм"].value == "843x595x378"
    assert specs["Габарити (ВхШхГ), мм"].group == "Установка"
    assert specs["Об`єм барабану, л"].value == "42"
    assert specs["Макс. швидкість віджиму, об/хв"].value == "1200"
    assert specs["Максимальне завантаження"].value == "6 кг"
    assert specs["Потужність, Вт"].value == "1900"
    assert specs["Вага, кг"].value == "58.5"
    assert specs["Номер продукту (PNC)"].value == "914 342 438"
    assert specs["Країна виробництва"].value == "Україна"
    assert specs["Інверторний двигун"].value == "Так"
    assert "Функція відкладеного пуску" not in specs
    assert len(record.specs) == 22
    assert record.rating_value == 4.8
    assert record.rating_count == 99
    assert len(record.reviews) == 1
    assert record.reviews[0].rating == 5.0
    assert all("Anton" not in r.text for r in record.reviews)
    offer = record.offers[0]
    assert offer.price == Decimal("17299")
    assert offer.availability == Availability.OUT_OF_STOCK
    assert offer.shop == "Electrolux"
    assert [r.url for r in fetch.requests] == [WASHER_URL, occ_product_url("914342438")]
    assert fetch.requests[1].headers["Accept"] == "application/json"
    assert "Габарити (ВхШхГ), мм: 843x595x378" in record.page_text
    decision = decide_identity(
        MODEL,
        CandidateEvidence(url=WASHER_URL, brand=record.brand, title=record.title, page_text=record.page_text),
    )
    assert decision.accepted


async def test_extract_keeps_specs_when_store_api_fails() -> None:
    fetch = FixtureFetchClient({WASHER_URL: fixture_text(DOMAIN, "product_ews6426wu.html.gz")})
    page = await fetch.fetch(FetchRequest(url=WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is not None
    assert record.extractor == "adapter:electrolux:css"
    assert record.offers == []
    assert record.model_strings == ["EWS6426WU"]


async def test_extract_falls_back_to_generic_without_specifications() -> None:
    fetch = FixtureFetchClient(
        {WASHER_URL: "<html><head><title>Electrolux</title></head><body></body></html>"}
    )
    page = await fetch.fetch(FetchRequest(url=WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is None or record.extractor != "adapter:electrolux:css"
    assert len(fetch.requests) == 1


async def test_search_is_not_used_because_robots_forbids_it() -> None:
    fetch = FixtureFetchClient({})
    assert await ADAPTER.search(MODEL, Intent.SPECS, fetch) == []
    assert fetch.requests == []
