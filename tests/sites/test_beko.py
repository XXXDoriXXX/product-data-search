from picklens.domain import FetchRequest, Intent
from picklens.identity.matcher import CandidateEvidence, decide_identity
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.sites.adapters.beko import ADAPTER, search_url
from tests.sites.helpers import fixture_client

DOMAIN = "beko.com"
WASHER_URL = "https://www.beko.com/ua-uk/produkcia/pralni-masini/freestanding-washing-machine-8-kg-1400-rpm-b5wfu58436w"
MODEL = normalize_model("B5WFU58436W", "Beko")


def client() -> FixtureFetchClient:
    return fixture_client(
        DOMAIN,
        {
            WASHER_URL: "product_b5wfu58436w.html.gz",
            search_url("B5WFU58436W"): "search_b5wfu58436w.html.gz",
            search_url("WUE6512XAW"): "search_wue6512xaw.html.gz",
        },
    )


def test_is_product_url() -> None:
    assert ADAPTER.is_product_url(WASHER_URL)
    assert not ADAPTER.is_product_url("https://www.beko.com/ua-uk/produkcia/pralni-masini")
    assert not ADAPTER.is_product_url(
        "https://www.beko.com/pl-pl/produkty/pralki/freestanding-washing-machine-8-kg-1400-rpm-b5wfu58436w"
    )
    assert not ADAPTER.is_product_url("https://www.beko.ua/ua-uk/produkcia/pralni-masini/x-b5wfu58436w")


def test_search_url_uses_the_modal_search_fragment() -> None:
    assert search_url("B5WFU58436W") == (
        "https://www.beko.com/content/bekoglobal/ua/uk/ajax-container/jcr:content/root/responsivegrid/"
        "modalsearch.ajax.html?search=B5WFU58436W"
    )


async def test_extract_reads_property_tables() -> None:
    fetch = client()
    page = await fetch.fetch(FetchRequest(url=WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is not None
    assert record.extractor == "adapter:beko:css"
    assert record.title == "B5WFU58436W: Пральна машинка, інвертор, 50 см, 8 кг, 1400 об/хв"
    assert record.brand == "Beko"
    assert record.model_strings == ["B5WFU58436W"]
    assert record.gtins == ["8690842491160"]
    assert record.breadcrumbs == ["Прання і прасування", "Пральні машини", "З фронтальним завантаженням"]
    specs = {s.label: s for s in record.specs}
    assert specs["Завантаження для прання"].value == "8 кг"
    assert specs["Завантаження для прання"].group == "Продуктивність та споживання"
    assert specs["Клас енергоефективності"].value == "На 10% ефективніше, ніж A+++"
    assert specs["Рівень шуму віджиму"].value == "73 дБА"
    assert specs["Глибина (з врахуванням виступаючих частин)"].value == "55 cm"
    assert specs["Річне споживання води"].value == "10845 л"
    assert specs["Вага"].value == "70 кг"
    assert specs["Захист від дітей"].value == "Так"
    assert specs["Захист від дітей"].group == "Безпека"
    assert specs["Тип встановлення"].group == "Основні характеристики"
    assert len(record.specs) == 60
    assert record.offers == []
    decision = decide_identity(
        MODEL,
        CandidateEvidence(url=WASHER_URL, brand=record.brand, title=record.title, page_text=record.page_text),
    )
    assert decision.accepted


async def test_extract_falls_back_to_generic_without_property_tables() -> None:
    fetch = FixtureFetchClient({WASHER_URL: "<html><head><title>Beko</title></head><body></body></html>"})
    page = await fetch.fetch(FetchRequest(url=WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is None or record.extractor != "adapter:beko:css"


async def test_search_returns_product_card_for_the_model() -> None:
    fetch = client()
    hits = await ADAPTER.search(MODEL, Intent.SPECS, fetch)
    assert [r.url for r in fetch.requests] == [search_url("B5WFU58436W")]
    assert [h.url for h in hits] == [WASHER_URL]
    assert hits[0].title == "B5WFU58436W Пральна машинка, інвертор, 50 см, 8 кг, 1400 об/хв"
    assert hits[0].provider == "site:beko.com"


async def test_search_drops_cards_of_other_models() -> None:
    neighbour = normalize_model("B5WFU58436S", "Beko")
    fetch = fixture_client(DOMAIN, {search_url("B5WFU58436S"): "search_b5wfu58436w.html.gz"})
    assert await ADAPTER.search(neighbour, Intent.SPECS, fetch) == []


async def test_search_handles_empty_result() -> None:
    fetch = client()
    assert await ADAPTER.search(normalize_model("WUE6512XAW", "Beko"), Intent.SPECS, fetch) == []
