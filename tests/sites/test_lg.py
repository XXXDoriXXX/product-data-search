from datetime import UTC, datetime

from picklens.domain import ExtractedRecord, FetchRequest, FetchResult, Intent
from picklens.identity.matcher import CandidateEvidence, decide_identity
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.sites.adapters.lg import ADAPTER, REVIEWS_API, candidate_urls, category_for
from tests.sites.helpers import fixture_client, fixture_text

DOMAIN = "lg.com"
FRIDGE_URL = "https://www.lg.com/ua/refrigerators/lg-GA-B509SQKM"
WASHER_URL = "https://www.lg.com/ua/washing-machines/lg-F2J3WN0W"
NEW_WASHER_URL = "https://www.lg.com/ua/washing-machines/lg-f2y5ps3w"
FRIDGE = normalize_model("GA-B509SQKM", "LG")
RETIRED_FRIDGE = normalize_model("GA-B509SQKL", "LG")
RETIRED_WASHER = normalize_model("F2J3WS2W", "LG")


async def extract(url: str, product: str, reviews: str) -> tuple[FixtureFetchClient, ExtractedRecord | None]:
    fetch = fixture_client(DOMAIN, {url: product, REVIEWS_API: reviews})
    page = await fetch.fetch(ADAPTER.product_request(url))
    return fetch, await ADAPTER.extract(url, page, fetch)


def test_is_product_url() -> None:
    assert ADAPTER.is_product_url(FRIDGE_URL)
    assert ADAPTER.is_product_url(NEW_WASHER_URL)
    assert ADAPTER.is_product_url("https://www.lg.com/ua/refrigerators/lg-GA-B489BEQA-bottom-freezer")
    assert not ADAPTER.is_product_url("https://www.lg.com/ua/washing-machines")
    assert not ADAPTER.is_product_url("https://www.lg.com/ua/washing-machines-turbowash")
    assert not ADAPTER.is_product_url("https://www.lg.com/ua/televisions/lg-OLED55C4RLA")
    assert not ADAPTER.is_product_url("https://www.lg.com/uk/washing-machines/lg-F2J3WN0W")


def test_candidate_urls_follow_model_prefix() -> None:
    assert category_for(FRIDGE) == "refrigerators"
    assert category_for(RETIRED_WASHER) == "washing-machines"
    assert category_for(normalize_model("MS2042DB", "LG")) == "microwave-ovens"
    assert category_for(normalize_model("OLED55C4RLA", "LG")) is None
    assert candidate_urls(RETIRED_FRIDGE) == [
        "https://www.lg.com/ua/refrigerators/lg-GA-B509SQKL",
        "https://www.lg.com/ua/refrigerators/lg-ga-b509sqkl",
    ]
    assert candidate_urls(normalize_model("GAB509SQKL", "LG"))[0].endswith("/lg-GA-B509SQKL")


async def test_extract_fridge_specs_and_reviews() -> None:
    fetch, record = await extract(FRIDGE_URL, "product_ga-b509sqkm.html.gz", "reviews_md06237457.json.gz")
    assert record is not None
    assert fetch.requests[1].method == "POST"
    assert "modelId=MD06237457" in str(fetch.requests[1].body)
    assert record.extractor == "adapter:lg:css"
    assert record.model_strings == ["GA-B509SQKM"]
    assert str(record.title).startswith("LG GA-B509SQKM 384 л| Холодильник")
    assert record.brand == "LG"
    assert record.gtins == []
    assert record.offers == []
    assert record.breadcrumbs == ["Додому", "ПОБУТОВА ТЕХНІКА", "Холодильники", "GA-B509SQKM"]
    specs = {s.label: s for s in record.specs}
    assert specs["Клас енергоспоживання"].value == "А++"
    assert specs["Клас енергоспоживання"].group == "ОСНОВНІ ХАРАКТЕРИСТИКИ"
    assert specs["Об’єм корисний (загальний), л"].value == "384"
    assert specs["Розміри, без упаковки (ШхВхГ), мм"].value == "595x2030x682"
    assert specs["Рівень шуму, Дб"].value == "36"
    assert specs["Енергоспоживання, кВт*год за рік"].value == "254"
    assert len(record.specs) == 47
    assert record.rating_count == 31
    assert len(record.reviews) == 10
    assert record.reviews[0].text.startswith("Хороший\nХороший холодильник")
    assert record.reviews[0].rating == 5.0
    assert record.reviews[0].published_at == datetime(2021, 4, 15, 19, 41, 37, tzinfo=UTC)
    assert all("ВикторЯ" not in r.text for r in record.reviews)
    decision = decide_identity(
        FRIDGE,
        CandidateEvidence(url=FRIDGE_URL, brand=record.brand, title=record.title, page_text=record.page_text),
    )
    assert decision.accepted
    assert not decide_identity(
        RETIRED_FRIDGE,
        CandidateEvidence(url=FRIDGE_URL, brand=record.brand, title=record.title, page_text=record.page_text),
    ).accepted


async def test_extract_washer_specs() -> None:
    _, record = await extract(WASHER_URL, "product_f2j3wn0w.html.gz", "reviews_md06115136.json.gz")
    assert record is not None
    assert record.model_strings == ["F2J3WN0W"]
    specs = {s.label: s.value for s in record.specs}
    assert specs["Максимальне завантаження при пранні, кг"] == "6.5"
    assert specs["Розміри пристрою (ШхВхГ), мм"] == "600 x 850 x 440"
    assert specs["Клас енергоефективності (Прання)"] == "A+++"
    assert specs["Віджим"] == "1200/1000/800/400/Без віджиму"
    assert record.rating_count == 41
    assert record.reviews


async def test_extract_rejects_redirect_to_category() -> None:
    page = FetchResult(
        url="https://www.lg.com/ua/washing-machines/lg-F2J3WS2W",
        final_url="https://www.lg.com/ua/washing-machines",
        status=200,
        body=fixture_text(DOMAIN, "product_f2j3wn0w.html.gz"),
        level=1,
        fetched_at=datetime.now(UTC),
    )
    assert await ADAPTER.extract(page.url, page, FixtureFetchClient()) is None


async def test_extract_falls_back_to_generic_without_spec_block() -> None:
    fetch = FixtureFetchClient({FRIDGE_URL: "<html><head><title>LG</title></head><body></body></html>"})
    page = await fetch.fetch(FetchRequest(url=FRIDGE_URL))
    record = await ADAPTER.extract(FRIDGE_URL, page, fetch)
    assert record is not None
    assert record.extractor != "adapter:lg:css"


async def test_search_finds_uppercase_product_page() -> None:
    fetch = fixture_client(DOMAIN, {FRIDGE_URL: "product_ga-b509sqkm.html.gz"})
    hits = await ADAPTER.search(FRIDGE, Intent.SPECS, fetch)
    assert [r.url for r in fetch.requests] == [FRIDGE_URL]
    assert [h.url for h in hits] == [FRIDGE_URL]
    assert hits[0].title.startswith("LG GA-B509SQKM ")


async def test_search_falls_back_to_lowercase_slug() -> None:
    upper = "https://www.lg.com/ua/washing-machines/lg-F2Y5PS3W"
    fetch = fixture_client(
        DOMAIN, {upper: (404, "product_f2j3wn0w.html.gz"), NEW_WASHER_URL: "product_f2y5ps3w.html.gz"}
    )
    hits = await ADAPTER.search(normalize_model("F2Y5PS3W", "LG"), Intent.ALL, fetch)
    assert [r.url for r in fetch.requests] == [upper, NEW_WASHER_URL]
    assert [h.url for h in hits] == [NEW_WASHER_URL]


async def test_search_rejects_page_of_another_model() -> None:
    fetch = fixture_client(
        DOMAIN, {"https://www.lg.com/ua/refrigerators/lg-GA-B509SQKL": "product_ga-b509sqkm.html.gz"}
    )
    assert await ADAPTER.search(RETIRED_FRIDGE, Intent.SPECS, fetch) == []


async def test_search_returns_nothing_for_retired_or_unknown_models() -> None:
    fetch = FixtureFetchClient()
    assert await ADAPTER.search(RETIRED_WASHER, Intent.SPECS, fetch) == []
    assert len(fetch.requests) == 2
    assert await ADAPTER.search(normalize_model("OLED55C4RLA", "LG"), Intent.SPECS, fetch) == []
    assert len(fetch.requests) == 2
