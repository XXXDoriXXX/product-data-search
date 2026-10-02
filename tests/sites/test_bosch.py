from picklens.domain import FetchRequest, Intent
from picklens.identity.matcher import CandidateEvidence, decide_identity
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.sites.adapters.bosch import ADAPTER, flight_text, short_url
from tests.sites.helpers import fixture_client, fixture_text

DOMAIN = "bosch-home.ua"
WASHER_URL = "https://www.bosch-home.ua/uk/mkt-product/WAN28263UA"
DISHWASHER_SHORT_URL = "https://www.bosch-home.ua/uk/mkt-product/SMS4IKC62T"
DISHWASHER_URL = "https://www.bosch-home.ua/uk/mkt-product/posudomyini-mashyny/okremostoiachi-posudomyini-mashyny/posudomyini-mashyny-shyrynoiu-60sm/SMS4IKC62T"
WASHER = normalize_model("WAN28263UA", "Bosch")
DISHWASHER = normalize_model("SMS4IKC62T", "Bosch")


def client() -> FixtureFetchClient:
    return fixture_client(
        DOMAIN,
        {
            WASHER_URL: "product_wan28263ua.html.gz",
            DISHWASHER_SHORT_URL: "product_sms4ikc62t.html.gz",
            DISHWASHER_URL: "product_sms4ikc62t.html.gz",
        },
    )


def test_is_product_url() -> None:
    assert ADAPTER.is_product_url(WASHER_URL)
    assert ADAPTER.is_product_url(DISHWASHER_URL)
    assert ADAPTER.is_product_url(
        "https://www.bosch-home.ua/uk/mkt-product/holodylnyky-ta-morozylni-kamery/holodylnyky-z-morozylnoiu-kameroiu/okremostoiachi-holodylnyky-z-morozylnoiu-kameroiu-znyzu/KGN39VL316"
    )
    assert not ADAPTER.is_product_url("https://www.bosch-home.ua/uk/mkt-category/posudomyini-mashyny")
    assert not ADAPTER.is_product_url(
        "https://www.bosch-home.ua/uk/mkt-product/kavomashyny/avtomatychni/TIE20504"
    )
    assert not ADAPTER.is_product_url("https://www.bosch-home.ua/ru/mkt-product/WAN28263UA")
    assert not ADAPTER.is_product_url("https://www.bosch-home.ua/uk/search/?q=WAN28263UA")
    assert ADAPTER.matches("https://bosch-home.ua/uk/mkt-product/WAN28263UA")
    assert not ADAPTER.matches("https://www.bosch-home.com.ua/uk/mkt-product/WAN28263UA")


def test_flight_payload_is_decoded() -> None:
    flight = flight_text(fixture_text(DOMAIN, "product_wan28263ua.html.gz"))
    assert '"overviewSpecifications":[' in flight


async def test_extract_washer_overview_specs_and_gtin() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is not None
    assert record.extractor == "adapter:bosch:json"
    assert (
        record.title
        == "Bosch WAN28263UA Серія 4 Пральна машина з фронтальним завантаженням 8 kg 1400 об./хв."
    )
    assert record.brand == "Bosch"
    assert record.model_strings == ["WAN28263UA"]
    assert record.gtins == ["4242005394647"]
    assert record.breadcrumbs == ["Прилади", "WAN28263UA"]
    assert record.offers == []
    assert record.rating_value == 4.6
    assert record.rating_count == 9
    specs = {s.label: s for s in record.specs}
    assert specs["Розміри приладу"].value == "848x598x550 мм"
    assert specs["Розміри приладу"].group == "Технічний огляд"
    assert specs["Об'єм завантаження"].value == "8.0 кг"
    assert specs["Захист від протікання води: AquaStop"].value == "Ні"
    assert specs["Швидкість віджиму"].value == "0 - 1400 U/min"
    assert specs["Швидкість віджиму"].group == "Специфікації"
    assert specs['Об"єм барабану'].value == "55 літри"
    assert specs["Розміри приладу (ВхШ)"].value == "84.8 см x 59.8 см"
    assert specs["Глубина приладу"].value == "55.0 см"
    assert specs["Діаметр отвору завантажувального люка"].value.startswith("30 см, колір рамки дверцят")
    features = [s.value for s in record.specs if s.label == "Специфікації"]
    assert "Контроль дисбалансу" in features
    assert "Захист від протікання води: AquaStop: Ні" in record.page_text
    decision = decide_identity(
        WASHER,
        CandidateEvidence(url=WASHER_URL, brand=record.brand, title=record.title, page_text=record.page_text),
    )
    assert decision.accepted


async def test_extract_dishwasher_energy_class_and_drops_priceless_retailer_offers() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(DISHWASHER_URL))
    record = await ADAPTER.extract(DISHWASHER_URL, page, fetch)
    assert record is not None
    assert record.model_strings == ["SMS4IKC62T"]
    assert record.gtins == ["4242005346790"]
    assert record.breadcrumbs[-2:] == ["Посудомийні машини шириною 60см", "SMS4IKC62T"]
    assert record.offers == []
    specs = {s.label: s.value for s in record.specs}
    assert specs["Клас енергоефективності (Директива (ЄС) 2017/1369)"] == "D"
    assert specs["Клас енергоефективності"] == "D"
    assert specs["Home Connect"] == "Так"
    assert specs["Споживання води"] == "9.5 л"
    assert specs["Місткіть"] == "13 комплектів"
    assert specs["Рівень шуму"] == "48 дБ"
    assert specs["Розміри приладу (ВxШxГ)"] == "84.5 x 60 x 60 см"
    assert specs["Вага брутто"] == "46.8 кг"


async def test_extract_falls_back_to_generic_without_flight_specs() -> None:
    fetch = FixtureFetchClient({WASHER_URL: "<html><head><title>WAN28263UA | BOSCH UA</title></head></html>"})
    page = await fetch.fetch(FetchRequest(url=WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is not None
    assert record.extractor != "adapter:bosch:json"


async def test_search_uses_short_product_url() -> None:
    fetch = client()
    hits = await ADAPTER.search(WASHER, Intent.SPECS, fetch)
    assert [r.url for r in fetch.requests] == [short_url(WASHER)]
    assert [h.url for h in hits] == [WASHER_URL]
    assert hits[0].title.startswith("Bosch WAN28263UA Серія 4")


async def test_search_returns_canonical_category_url() -> None:
    hits = await ADAPTER.search(DISHWASHER, Intent.ALL, client())
    assert [h.url for h in hits] == [DISHWASHER_URL]


async def test_search_rejects_missing_or_other_model() -> None:
    missing = normalize_model("SMS4HVI33E", "Bosch")
    assert await ADAPTER.search(missing, Intent.SPECS, client()) == []
    other = normalize_model("WAN28263UA", "Bosch")
    fetch = fixture_client(DOMAIN, {short_url(other): "product_sms4ikc62t.html.gz"})
    assert await ADAPTER.search(other, Intent.SPECS, fetch) == []
