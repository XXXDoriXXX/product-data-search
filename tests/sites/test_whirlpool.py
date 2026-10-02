from picklens.domain import FetchRequest, Intent
from picklens.identity.matcher import CandidateEvidence, decide_identity
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.sites.adapters.whirlpool import ADAPTER, CATEGORY_PATHS, HOST
from tests.sites.helpers import fixture_client

DOMAIN = "whirlpool.com.ua"
WASHER_URL = (
    "https://www.whirlpool.com.ua/w/"
    "pral-na-mashina-whirlpool-z-frontal-nim-zavantazhennyam-solo-8-kg-ffb-8248-bv-ua/859991632760"
)
WASHERS_URL = HOST + "/pobutova-tehnika/pral-ni-mashini/pral-ni-mashini"
FRIDGES_URL = HOST + "/pobutova-tehnika/holodil-niki/holodil-niki"
MODEL = normalize_model("FFB 8248 BV UA", "Whirlpool")


def client() -> FixtureFetchClient:
    return fixture_client(
        DOMAIN,
        {
            WASHER_URL: "product_ffb-8248-bv-ua.html.gz",
            WASHERS_URL: "category_pral-ni-mashini.html.gz",
            FRIDGES_URL: "category_holodil-niki.html.gz",
        },
    )


def test_is_product_url() -> None:
    assert ADAPTER.is_product_url(WASHER_URL)
    assert not ADAPTER.is_product_url(WASHERS_URL)
    assert not ADAPTER.is_product_url(
        "https://www.whirlpool.com.ua/faq/yak-doglyadati-za-pral-noyu-mashinoyu"
    )
    assert not ADAPTER.is_product_url("https://www.whirlpool.com.ua/wp-search?text=FFB")
    assert not ADAPTER.is_product_url("https://www.indesit.ua/w/pral-na-mashina/859991632760")


async def test_extract_reads_technical_data_panel() -> None:
    fetch = client()
    page = await fetch.fetch(FetchRequest(url=WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is not None
    assert record.extractor == "adapter:whirlpool:css"
    assert record.title == "Пральна машина Whirlpool з фронтальним завантаженням соло: 8 кг - FFB 8248 BV UA"
    assert record.brand == "Whirlpool"
    assert record.model_strings == ["FFB 8248 BV UA"]
    assert record.gtins == ["8003437048111"]
    assert record.breadcrumbs == ["Пральні машини"]
    specs = {s.label: s for s in record.specs}
    assert specs["Клас енергоефективності"].value == "A+++"
    assert specs["Клас енергоефективності"].group == "Продуктивність"
    assert specs["Рівень шуму під час віджиму (дБ(А)"].value == "79"
    assert specs["Максимальна швидкість віджиму (об./хв.)"].value == "1200"
    assert specs["Вага (кг)"].value == "67.000"
    assert specs["Висота (см)"].value == "84.5"
    assert specs["Глибина (см)"].group == "Габарити"
    assert specs["Програми"].value.startswith("Делікатне, Полоскання та злив, Швидке прання 30'")
    assert len(record.specs) == 26
    assert record.offers == []
    assert "Штрих-код: 8003437048111" in record.page_text
    decision = decide_identity(
        MODEL,
        CandidateEvidence(url=WASHER_URL, brand=record.brand, title=record.title, page_text=record.page_text),
    )
    assert decision.accepted


async def test_extract_falls_back_to_generic_without_spec_panel() -> None:
    fetch = FixtureFetchClient(
        {WASHER_URL: "<html><head><title>Whirlpool</title></head><body></body></html>"}
    )
    page = await fetch.fetch(FetchRequest(url=WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is None or record.extractor != "adapter:whirlpool:css"


async def test_search_scans_category_listing_and_stops_at_first_match() -> None:
    fetch = client()
    hits = await ADAPTER.search(MODEL, Intent.SPECS, fetch)
    assert [r.url for r in fetch.requests] == [WASHERS_URL]
    assert [h.url for h in hits] == [WASHER_URL]
    assert hits[0].title == "Пральна машина Whirlpool з фронтальним завантаженням соло: 8 кг - FFB 8248 BV UA"
    assert hits[0].snippet == "FFB 8248 BV UA"
    assert hits[0].provider == "site:whirlpool.com.ua"


async def test_search_filters_neighbour_models_and_moves_to_next_category() -> None:
    fetch = client()
    hits = await ADAPTER.search(normalize_model("W5 911E OX", "Whirlpool"), Intent.SPECS, fetch)
    assert [r.url for r in fetch.requests] == [WASHERS_URL, FRIDGES_URL]
    assert len(hits) == 1
    assert "W5 911E OX" in hits[0].title
    assert "W5 811E OX" not in hits[0].title


async def test_search_returns_nothing_for_missing_model() -> None:
    fetch = client()
    assert await ADAPTER.search(normalize_model("FFB 7038 BV UA", "Whirlpool"), Intent.SPECS, fetch) == []
    assert [r.url for r in fetch.requests] == [HOST + path for path in CATEGORY_PATHS]
