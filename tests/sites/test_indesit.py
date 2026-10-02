from picklens.domain import FetchRequest, Intent
from picklens.identity.matcher import CandidateEvidence, decide_identity
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.sites.adapters.indesit import ADAPTER, CATEGORY_PATHS, HOST
from tests.sites.helpers import fixture_client

DOMAIN = "indesit.ua"
WASHER_URL = (
    "https://www.indesit.ua/uk_UA/i/"
    "pral-na-mashina-indesit-z-frontal-nim-zavantazhennyam-solo-6-kg-omtwse-61051-wk-ua/f158824"
)
WASHERS_URL = HOST + "/uk_UA/pobutova-tehnika/pral-ni-mashini/pral-ni-mashini"
MODEL = normalize_model("OMTWSE 61051 WK UA", "Indesit")


def client() -> FixtureFetchClient:
    return fixture_client(
        DOMAIN,
        {
            WASHER_URL: "product_omtwse-61051-wk-ua.html.gz",
            WASHERS_URL: "category_pral-ni-mashini.html.gz",
        },
    )


def test_product_urls_and_ukrainian_request() -> None:
    russian = WASHER_URL.replace("/uk_UA/", "/ru_UA/")
    assert ADAPTER.is_product_url(WASHER_URL)
    assert ADAPTER.is_product_url(russian)
    assert ADAPTER.product_request(russian).url == WASHER_URL
    assert ADAPTER.product_request(WASHER_URL).url == WASHER_URL
    assert not ADAPTER.is_product_url(WASHERS_URL)
    assert not ADAPTER.is_product_url("https://www.indesit.ua/uk_UA/id-search?search=OMTWSE")
    assert not ADAPTER.is_product_url("https://www.indesit.ua/uk_UA/Landings/Pral-na-mashina-Innex")
    assert not ADAPTER.is_product_url("https://indesit.com.ua/ua/731-omtwse-61051-wk-ua.html")


async def test_extract_reads_full_table() -> None:
    fetch = client()
    page = await fetch.fetch(FetchRequest(url=WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is not None
    assert record.extractor == "adapter:indesit:css"
    assert (
        record.title == "Пральна машина Indesit з фронтальним завантаженням соло: 6 кг - OMTWSE 61051 WK UA"
    )
    assert record.brand == "Indesit"
    assert record.model_strings == ["OMTWSE 61051 WK UA"]
    assert record.gtins == ["8050147588246"]
    assert record.breadcrumbs == ["Пральні машини"]
    specs = {s.label: s for s in record.specs}
    assert specs["Клас енергоефективності"].value == "A+++"
    assert specs["Клас енергоефективності"].group == "Енергоспоживання"
    assert specs["Максимальна швидкість віджиму (об./хв.)"].value == "1000"
    assert specs["Рівень шуму під час прання (дБ(А)"].value == "59"
    assert specs["Глибина (см)"].value == "42.5"
    assert specs["Висота (см)"].value == "85.0"
    assert specs["Завантаження (кг)"].value == "6"
    assert specs["12NC"].value == "859991588240"
    assert specs["Програми"].value.startswith("Бавовна 40°, Бавовна 60°")
    assert len(record.specs) == 22
    assert record.offers == []
    decision = decide_identity(
        MODEL,
        CandidateEvidence(url=WASHER_URL, brand=record.brand, title=record.title, page_text=record.page_text),
    )
    assert decision.accepted


async def test_extract_falls_back_to_generic_without_full_table() -> None:
    fetch = FixtureFetchClient({WASHER_URL: "<html><head><title>Indesit</title></head><body></body></html>"})
    page = await fetch.fetch(FetchRequest(url=WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is None or record.extractor != "adapter:indesit:css"


async def test_search_keeps_only_the_exact_model_from_listing() -> None:
    fetch = client()
    hits = await ADAPTER.search(MODEL, Intent.SPECS, fetch)
    assert [r.url for r in fetch.requests] == [WASHERS_URL]
    assert [h.url for h in hits] == [WASHER_URL]
    assert hits[0].snippet == "OMTWSE 61051 WK UA"


async def test_search_skips_neighbour_model_and_scans_all_categories_when_missing() -> None:
    fetch = client()
    hits = await ADAPTER.search(normalize_model("OMTWSE 61052 WK UA", "Indesit"), Intent.SPECS, fetch)
    assert hits == []
    assert [r.url for r in fetch.requests] == [HOST + path for path in CATEGORY_PATHS]
