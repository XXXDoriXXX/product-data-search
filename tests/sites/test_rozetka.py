from datetime import UTC, datetime

from picklens.domain import Availability, Intent
from picklens.identity.matcher import CandidateEvidence, decide_identity
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.sites.adapters.rozetka import (
    ADAPTER,
    CHARACTERISTIC_API,
    COMMENTS_API,
    MAIN_API,
    SEARCH_API,
    api_url,
)
from tests.sites.helpers import fixture_client

DOMAIN = "rozetka.com.ua"
PRODUCT_URL = "https://bt.rozetka.com.ua/ua/samsung_rb38t600fsa_ua/p330272713/"
MODEL = normalize_model("RB38T600FSA/UA", "Samsung")


def client() -> FixtureFetchClient:
    return fixture_client(
        DOMAIN,
        {
            api_url(SEARCH_API, text="RB38T600FSA"): "search_rb38t600fsa.json.gz",
            api_url(MAIN_API, goodsId="330272713"): "main_330272713.json.gz",
            api_url(CHARACTERISTIC_API, goodsId="330272713"): "characteristic_330272713.json.gz",
            api_url(
                COMMENTS_API, goods="330272713", page=1, sort="date", limit=10
            ): "comments_330272713.json.gz",
        },
    )


def test_product_request_uses_json_api() -> None:
    request = ADAPTER.product_request(PRODUCT_URL)
    assert request.url == api_url(MAIN_API, goodsId="330272713")
    assert request.max_level == 1
    assert ADAPTER.is_product_url(PRODUCT_URL)
    assert not ADAPTER.is_product_url("https://rozetka.com.ua/ua/refrigerators/c80125/")


async def test_extract_reads_main_characteristics_and_comments() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(PRODUCT_URL))
    record = await ADAPTER.extract(PRODUCT_URL, page, fetch)
    assert record is not None
    assert record.extractor == "adapter:rozetka:api"
    assert record.title == "Двокамерний холодильник Samsung RB38T600FSA/UA"
    assert record.brand == "Samsung"
    specs = {s.label: s.value for s in record.specs}
    assert specs["Загальний об'єм холодильника"] == "390 л"
    assert specs["Висота"] == "203 см"
    assert specs["Рівень шуму"] == "37 дБ"
    offer = record.offers[0]
    assert offer.price is not None
    assert offer.availability == Availability.OUT_OF_STOCK
    assert offer.shop == "Rozetka"
    assert record.reviews
    assert all("Мінін" not in r.text for r in record.reviews)
    assert record.reviews[0].published_at == datetime(2026, 9, 25, tzinfo=UTC)
    decision = decide_identity(
        MODEL,
        CandidateEvidence(
            url=PRODUCT_URL, brand=record.brand, title=record.title, page_text=record.page_text
        ),
    )
    assert decision.accepted


async def test_search_resolves_ids_and_keeps_only_matching_titles() -> None:
    fetch = client()
    hits = await ADAPTER.search(MODEL, Intent.SPECS, fetch)
    requested = [r.url for r in fetch.requests]
    assert requested[0] == api_url(SEARCH_API, text="RB38T600FSA")
    assert len(requested) <= 7
    assert all("RB38T600FSA" in h.title for h in hits)
