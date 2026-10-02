from datetime import UTC, datetime
from decimal import Decimal

from picklens.domain import Availability, FetchRequest, Intent
from picklens.identity.matcher import CandidateEvidence, decide_identity
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.sites.adapters.moyo import ADAPTER, page_url, parse_review_date, search_url
from tests.sites.helpers import fixture_client

DOMAIN = "moyo.ua"
WASHER_URL = "https://www.moyo.ua/ua/pralna_mashyna_electrolux_vertykalna_7kg_1200_a_60sm_dyspley_invertor_bilyy/683351.html"
MODEL = normalize_model("EW6T427U", "Electrolux")


def client() -> FixtureFetchClient:
    return fixture_client(
        DOMAIN,
        {
            WASHER_URL: "product_electrolux-ew6t427u-683351.html.gz",
            search_url("EW6T427U"): "search_ew6t427u.html.gz",
        },
    )


def test_product_request_maps_to_ukrainian_page() -> None:
    russian = "https://www.moyo.ua/pralna_mashyna_electrolux_vertykalna_7kg_1200_a_60sm_dyspley_invertor_bilyy/683351.html"
    assert ADAPTER.product_request(russian).url == WASHER_URL
    assert ADAPTER.product_request(WASHER_URL).url == WASHER_URL
    assert ADAPTER.is_product_url(WASHER_URL)
    assert ADAPTER.is_product_url(russian)
    assert not ADAPTER.is_product_url("https://www.moyo.ua/ua/bt/stiralnye_mashiny/")
    assert not ADAPTER.is_product_url("https://www.moyo.ua/ua/search/new/?q=EW6T427U")


async def test_extract_reads_spec_table_offer_and_reviews() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is not None
    assert record.extractor == "adapter:moyo:css"
    assert record.title == "Вертикальна пральна машина Electrolux EW6T427U"
    assert record.brand == "Electrolux"
    assert record.model_strings == ["EW6T427U"]
    assert record.gtins == ["7333394126722"]
    assert record.breadcrumbs == [
        "Інтернет-магазин",
        "Велика побутова техніка",
        "Пральні машини",
        "Electrolux",
    ]
    specs = {s.label: s for s in record.specs}
    assert specs["Споживання води за цикл"].value == "45 л"
    assert specs["Споживання води за цикл"].group == "Показники ефективності"
    assert specs["Габарити (ВхШхГ), см"].value == "89х40х60"
    assert specs["Швидкість віджиму, об/хв"].value == "1200"
    offer = record.offers[0]
    assert offer.price == Decimal("22499")
    assert offer.availability == Availability.IN_STOCK
    assert offer.shop == "MOYO"
    assert record.rating_value == 5.0
    assert record.rating_count == 5
    assert len(record.reviews) == 4
    review = record.reviews[0]
    assert review.rating == 5.0
    assert review.published_at == datetime(2026, 2, 7, tzinfo=UTC)
    assert "Переваги: Є багато функцій, гарно пере" in review.text
    assert "Недоліки: Як на мене їх немає" in review.text
    assert all("Юля" not in r.text and "Виталий" not in r.text for r in record.reviews)
    decision = decide_identity(
        MODEL,
        CandidateEvidence(url=WASHER_URL, brand=record.brand, title=record.title, page_text=record.page_text),
    )
    assert decision.accepted


async def test_extract_falls_back_to_generic_without_spec_table() -> None:
    fetch = FixtureFetchClient({WASHER_URL: "<html><head><title>Moyo</title></head><body></body></html>"})
    page = await fetch.fetch(FetchRequest(url=WASHER_URL))
    record = await ADAPTER.extract(WASHER_URL, page, fetch)
    assert record is not None
    assert record.extractor != "adapter:moyo:css"


def test_parse_review_date_reads_month_names() -> None:
    assert parse_review_date("31 січня 2026, 15:21") == datetime(2026, 1, 31, tzinfo=UTC)
    assert parse_review_date("5 мая 2025, 10:00") == datetime(2025, 5, 5, tzinfo=UTC)
    assert parse_review_date("вчора") is None


async def test_search_keeps_only_cards_with_the_model() -> None:
    fetch = client()
    hits = await ADAPTER.search(MODEL, Intent.OFFERS, fetch)
    assert [r.url for r in fetch.requests] == [search_url("EW6T427U")]
    assert [h.url for h in hits] == [WASHER_URL]
    assert hits[0].title == "Вертикальна пральна машина Electrolux EW6T427U"
    assert hits[0].price == Decimal("22499")


async def test_search_drops_noise_results() -> None:
    other = normalize_model("RB38C676ES9", "Samsung")
    fetch = fixture_client(DOMAIN, {search_url("RB38C676ES9"): "search_rb38c676es9.html.gz"})
    assert await ADAPTER.search(other, Intent.SPECS, fetch) == []


def keyword_client() -> FixtureFetchClient:
    return fixture_client(
        DOMAIN,
        {
            search_url("пральна машина"): "keyword_washing_machine.html.gz",
            page_url("пральна машина", 2): "keyword_washing_machine_page2.html.gz",
        },
    )


async def test_keyword_search_reads_cards_and_stops_at_limit() -> None:
    fetch = keyword_client()
    listings = await ADAPTER.keyword_search("пральна машина", fetch, 20)
    assert [r.url for r in fetch.requests] == [search_url("пральна машина")]
    assert len(listings) == 20
    assert all(item.url.startswith("https://www.moyo.ua/ua/") and item.shop == "MOYO" for item in listings)
    assert all(item.price is not None and item.domain == DOMAIN for item in listings)
    first = listings[0]
    assert first.title == "Прально-сушильна машина ARDESTO WDMW-106ISBD"
    assert first.url == "https://www.moyo.ua/ua/stiralno-sushilnaya_mashina_ardesto_wdmw-106isbd/558255.html"
    assert first.price == Decimal("18635")
    assert first.availability == Availability.OUT_OF_STOCK
    assert (
        first.details
        == "Вид: Прально-сушильна; Розмір: Повногабаритні 48-65 см; Тип двигуна: Інверторний; 12 відгуків"
    )
    assert listings[1].availability == Availability.IN_STOCK


async def test_keyword_search_requests_second_page_when_short() -> None:
    fetch = keyword_client()
    listings = await ADAPTER.keyword_search("пральна машина", fetch, 60)
    assert [r.url for r in fetch.requests] == [search_url("пральна машина"), page_url("пральна машина", 2)]
    assert len(listings) == 48
    assert len({item.url for item in listings}) == 48
    washer = next(item for item in listings if item.title == "Вертикальна пральна машина Electrolux EW6T427U")
    assert washer.url == WASHER_URL
    assert washer.availability == Availability.OUT_OF_STOCK
