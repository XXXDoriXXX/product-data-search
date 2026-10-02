from picklens.domain import FetchRequest, Intent
from picklens.identity.matcher import CandidateEvidence, decide_identity
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.sites.adapters.gorenje import ADAPTER
from tests.sites.helpers import fixture_client

DOMAIN = "ua.gorenje.com"
FRIDGE_URL = (
    "https://ua.gorenje.com/products/cooling-and-freezing/freestanding-refrigerators/"
    "REFRIG-HZF3268SED-NRK6192AXL4-GOR/p/000000000000736066"
)
MODEL = normalize_model("NRK6192AXL4", "Gorenje")


def test_is_product_url() -> None:
    assert ADAPTER.is_product_url(FRIDGE_URL)
    assert ADAPTER.is_product_url(
        "https://ua.gorenje.com/products/washing-and-drying/washing-machines/"
        "WASHER-PS26-66140-WG694A11-UA-GOR/p/000000000000747742"
    )
    assert not ADAPTER.is_product_url("https://ua.gorenje.com/products/cooling-and-freezing/c/cooling")
    assert not ADAPTER.is_product_url("https://ua.gorenje.com/search?text=NRK6192AXL4")
    assert not ADAPTER.is_product_url("https://gorenje.com.ua/kholodilnik-nrk6192axl4/")


async def test_extract_reads_tech_specs_ean_and_reviews() -> None:
    fetch = fixture_client(DOMAIN, {FRIDGE_URL: "product_nrk6192axl4.html.gz"})
    page = await fetch.fetch(FetchRequest(url=FRIDGE_URL))
    record = await ADAPTER.extract(FRIDGE_URL, page, fetch)
    assert record is not None
    assert record.extractor == "adapter:gorenje:css"
    assert (
        record.title
        == "G600 Окремо встановлений комбінований холодильник, 185 x 60 x 59.2 см, Сірий NRK6192AXL4"
    )
    assert record.brand == "Gorenje"
    assert record.model_strings == ["NRK6192AXL4"]
    assert record.gtins == ["3838782417320"]
    assert record.breadcrumbs == ["Холодильники та Морозильники", "Комбіновані холодильники"]
    specs = {(s.group, s.label): s.value for s in record.specs}
    assert specs[("Загальна інформація", "Клас енергоспоживання")] == "E"
    assert specs[("Загальна інформація", "Рівень шуму")] == "C"
    assert specs[("Технічні характеристики", "Рівень шуму")] == "38 дБ(А)"
    assert (
        specs[("Загальна інформація", "Кліматичні класи")] == "Субпомірний, Помірний, Субтропічний, Тропічний"
    )
    assert specs[("Продуктивність", "Загальний об'єм")] == "300 л"
    assert specs[("Продуктивність", "Споживання електроенергії на рік")] == "242 кВт"
    assert specs[("Технічні характеристики", "Висота")] == "1850 мм"
    assert specs[("Технічні характеристики", "Глибина")] == "592 мм"
    assert specs[("Технічні характеристики", "Холодоагент")] == "R600a"
    assert specs[("Технічні характеристики", "EAN код")] == "3838782417320"
    assert len(record.specs) == 67
    assert record.offers == []
    assert record.rating_count == 145
    assert record.rating_value is not None
    assert round(record.rating_value, 2) == 4.87
    assert len(record.reviews) > 100
    assert record.reviews[0].rating == 5.0
    assert record.reviews[0].text.startswith("Холодильник чудовий")
    decision = decide_identity(
        MODEL,
        CandidateEvidence(url=FRIDGE_URL, brand=record.brand, title=record.title, page_text=record.page_text),
    )
    assert decision.accepted


async def test_extract_falls_back_to_generic_without_tech_specs() -> None:
    fetch = FixtureFetchClient({FRIDGE_URL: "<html><head><title>Gorenje</title></head><body></body></html>"})
    page = await fetch.fetch(FetchRequest(url=FRIDGE_URL))
    record = await ADAPTER.extract(FRIDGE_URL, page, fetch)
    assert record is None or record.extractor != "adapter:gorenje:css"


async def test_search_is_not_used_because_robots_forbids_it() -> None:
    fetch = FixtureFetchClient({})
    assert await ADAPTER.search(MODEL, Intent.SPECS, fetch) == []
    assert fetch.requests == []
