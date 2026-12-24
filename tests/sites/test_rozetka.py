import json
from datetime import UTC, datetime

from pds.domain import Availability, Intent
from pds.identity.matcher import CandidateEvidence, decide_identity
from pds.identity.normalizer import normalize_model
from pds.mocks import FixtureFetchClient
from pds.sites.adapters.rozetka import (
    ADAPTER,
    CHARACTERISTIC_API,
    COMMENTS_API,
    DETAILS_API,
    MAIN_API,
    SEARCH_API,
    api_url,
    goods_id,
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
    found = {"data": {"goods": [{"id": 330272713}, {"id": 330272714}, {"id": 330272715}]}}
    details = {
        "data": [
            {
                "id": 330272713,
                "title": "Холодильник Samsung RB38T600FSA/UA",
                "href": PRODUCT_URL,
                "price": 25999,
            },
            {"id": 330272714, "title": "Холодильник Samsung RB38T603FSA/UA", "href": f"{PRODUCT_URL}?b"},
            {"id": 330272715, "title": None, "href": None},
        ]
    }
    fetch = FixtureFetchClient(
        {
            api_url(SEARCH_API, text="RB38T600FSA"): json.dumps(found),
            api_url(DETAILS_API, ids="330272713,330272714,330272715"): json.dumps(details),
        }
    )
    hits = await ADAPTER.search(MODEL, Intent.SPECS, fetch)
    assert [(h.url, h.rank) for h in hits] == [(PRODUCT_URL, 1)]
    assert len(fetch.requests) == 2


async def test_a_product_with_variants_keeps_its_own_page_instead_of_the_group_page() -> None:
    found = {"data": {"goods": [{"id": 330272713}]}}
    item = {
        "id": 330272713,
        "title": "Холодильник Samsung",
        "title_original": "Холодильник Samsung RB38T600FSA/UA",
        "href": "https://bt.rozetka.com.ua/ua/samsung-rb38t600/g69984117/",
        "price": 25999,
    }
    fetch = FixtureFetchClient(
        {
            api_url(SEARCH_API, text="RB38T600FSA"): json.dumps(found),
            api_url(SEARCH_API, text="холодильник"): json.dumps(found),
            api_url(DETAILS_API, ids="330272713"): json.dumps({"data": [item]}),
            api_url(MAIN_API, goodsId=330272713): json.dumps({"data": {"href": PRODUCT_URL}}),
        }
    )
    [hit] = await ADAPTER.search(MODEL, Intent.OFFERS, fetch)
    assert hit.url == PRODUCT_URL
    [listing] = await ADAPTER.keyword_search("холодильник", fetch, 10)
    assert listing.url == "https://rozetka.com.ua/ua/330272713/p330272713/"


async def test_products_stay_in_the_order_rozetka_found_them() -> None:
    found = {"data": {"goods": [{"id": 330272713}, {"id": 330272714}]}}
    items = [
        {"id": n, "title": "Samsung RB38T600FSA/UA", "href": f"https://rozetka.com.ua/ua/{n}/p{n}/"}
        for n in (330272714, 330272713)
    ]
    fetch = FixtureFetchClient(
        {
            api_url(SEARCH_API, text="RB38T600FSA"): json.dumps(found),
            api_url(DETAILS_API, ids="330272713,330272714"): json.dumps({"data": items}),
        }
    )
    hits = await ADAPTER.search(MODEL, Intent.OFFERS, fetch)
    assert [goods_id(hit.url) for hit in hits] == ["330272713", "330272714"]
