import json
from decimal import Decimal

from picklens.domain import Availability, Intent
from picklens.identity.matcher import CandidateEvidence, decide_identity
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.sites.adapters.olx import ADAPTER, mask_phones, offer_api_url, offer_id, search_url
from tests.sites.helpers import fixture_text

DOMAIN = "olx.ua"
NEW_URL = "https://www.olx.ua/d/uk/obyavlenie/prodam-pralnu-mashinu-indesit-ID11l2md.html"
USED_URL = "https://www.olx.ua/d/uk/obyavlenie/pralna-mashmna-bosch-wan28263ua-ID11dksF.html"
INDESIT = normalize_model("OMTWSE 61051 WK UA", "Indesit")
BOSCH = normalize_model("WAN28263UA", "Bosch")


def client() -> FixtureFetchClient:
    return FixtureFetchClient(
        {
            offer_api_url(935923121): fixture_text(DOMAIN, "offer_935923121.json.gz"),
            offer_api_url(934086089): fixture_text(DOMAIN, "offer_934086089.json.gz"),
            search_url("OMTWSE61051WK"): fixture_text(DOMAIN, "search_omtwse61051wk.json.gz"),
            search_url("WAN28263UA"): fixture_text(DOMAIN, "search_wan28263ua.json.gz"),
            search_url("RB38T600FSA"): fixture_text(DOMAIN, "search_rb38t600fsa.json.gz"),
            search_url("EW6SN406WI"): fixture_text(DOMAIN, "search_ew6sn406wi.json.gz"),
        }
    )


def test_offer_urls_map_to_offer_api() -> None:
    assert ADAPTER.searchable_for == {Intent.USED, Intent.OFFERS}
    assert offer_id(NEW_URL) == 935923121
    assert offer_id(USED_URL) == 934086089
    assert ADAPTER.is_product_url(
        "https://www.olx.ua/d/obyavlenie/prodam-pralnu-mashinu-indesit-ID11l2md.html"
    )
    assert not ADAPTER.is_product_url("https://www.olx.ua/uk/list/q-WAN28263UA/")
    request = ADAPTER.product_request(USED_URL)
    assert request.url == "https://www.olx.ua/api/v1/offers/934086089/"
    assert request.max_level == 1
    assert ADAPTER.product_request("https://www.olx.ua/uk/list/").url == "https://www.olx.ua/uk/list/"


async def test_extract_used_offer_with_city_and_no_personal_data() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(USED_URL))
    record = await ADAPTER.extract(USED_URL, page, fetch)
    assert record is not None
    assert record.extractor == "adapter:olx:json"
    assert record.title == "Пральна машмна Bosch WAN28263UA"
    assert record.brand == "Bosch"
    assert record.model_strings == []
    offer = record.offers[0]
    assert offer.price == Decimal("15000")
    assert offer.currency == "UAH"
    assert offer.condition == "used"
    assert offer.city == "Запоріжжя"
    assert offer.availability == Availability.IN_STOCK
    assert offer.shop == "OLX"
    assert offer.url == USED_URL
    assert {s.label: s.value for s in record.specs} == {
        "Спосіб встановлення": "Окремостоячий",
        "Марка пральної машини": "Bosch",
    }
    assert "Глибина - 55см" in record.page_text
    assert record.reviews == []
    dumped = record.model_dump_json()
    assert "user" not in page.body
    assert "+380" not in dumped
    decision = decide_identity(
        BOSCH,
        CandidateEvidence(url=USED_URL, brand=record.brand, title=record.title, page_text=record.page_text),
    )
    assert decision.accepted


async def test_extract_new_offer_whose_title_omits_model() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(NEW_URL))
    record = await ADAPTER.extract(NEW_URL, page, fetch)
    assert record is not None
    assert record.title == "Продам пральну машину INDESIT"
    offer = record.offers[0]
    assert offer.condition == "new"
    assert offer.price == Decimal("10500")
    assert offer.city == "Запоріжжя"
    assert "OMTWSE 61051 WK UA" in (record.description or "")
    assert "<br" not in record.page_text


async def test_search_keeps_title_and_description_matches() -> None:
    fetch = client()
    hits = await ADAPTER.search(INDESIT, Intent.USED, fetch)
    assert fetch.requests[0].url == "https://www.olx.ua/api/v1/offers/?offset=0&limit=20&query=OMTWSE61051WK"
    assert len(hits) == 9
    assert hits[0].provider == "site:olx.ua"
    assert hits[0].price == Decimal("8000")
    assert hits[0].snippet == "Одеса; Вживане"
    assert NEW_URL in [h.url for h in hits]
    bosch = await ADAPTER.search(BOSCH, Intent.OFFERS, fetch)
    assert [h.url for h in bosch] == [
        USED_URL,
        "https://www.olx.ua/d/uk/obyavlenie/pralna-mashina-bosh-wan28263ua-ID11be6f.html",
    ]


async def test_search_drops_parts_and_unrelated_listings() -> None:
    fetch = client()
    assert await ADAPTER.search(normalize_model("RB38T600FSA/UA", "Samsung"), Intent.USED, fetch) == []
    assert await ADAPTER.search(normalize_model("EW6SN406WI", "Electrolux"), Intent.USED, fetch) == []
    assert await ADAPTER.search(normalize_model("SMS4HVI33E", "Bosch"), Intent.USED, fetch) == []


async def test_extract_falls_back_without_json() -> None:
    fetch = FixtureFetchClient({offer_api_url(934086089): "<html><body><h1>x</h1></body></html>"})
    page = await fetch.fetch(ADAPTER.product_request(USED_URL))
    record = await ADAPTER.extract(USED_URL, page, fetch)
    assert record is None or record.extractor != "adapter:olx:json"


def test_mask_phones() -> None:
    assert mask_phones("Дзвоніть +38 (067) 123-45-67 після 18") == "Дзвоніть [телефон приховано] після 18"
    assert mask_phones("OMTWSE 61051 WK UA, 1000 об/хв") == "OMTWSE 61051 WK UA, 1000 об/хв"


CHAIR_URL = "https://www.olx.ua/d/uk/obyavlenie/krslo-kulik-system-ID11nqw6.html"


async def test_offer_id_from_the_url_is_checked_against_the_ad_it_returns() -> None:
    wrong = {
        "data": {
            "id": 936492646,
            "title": "Продається нежитлове приміщення — кафе «Дружба»",
            "url": "https://www.olx.ua/d/uk/obyavlenie/kafe-druzhba-ID11nqxk.html",
            "params": [],
        }
    }
    right = {
        "data": {
            "id": 936492584,
            "title": "Крісло Kulik System",
            "url": CHAIR_URL,
            "params": [
                {
                    "key": "price",
                    "name": "Ціна",
                    "value": {"value": 3500, "currency": "UAH", "label": "3 500 грн."},
                }
            ],
        }
    }
    html = (
        "<!doctype html><html><head><title>Крісло Kulik System: 3 500 грн</title>"
        '<script type="application/ld+json">'
        '{"@type": "Product", "name": "Крісло Kulik System", "sku": "936492584"}'
        "</script></head><body>" + "x" * 1000 + "</body></html>"
    )
    fetch = FixtureFetchClient(
        {
            offer_api_url(offer_id(CHAIR_URL) or 0): json.dumps(wrong),
            CHAIR_URL: html,
            offer_api_url(936492584): json.dumps(right),
        }
    )
    page = await fetch.fetch(ADAPTER.product_request(CHAIR_URL))
    record = await ADAPTER.extract(CHAIR_URL, page, fetch)
    assert record is not None
    assert record.title == "Крісло Kulik System"
    assert record.offers[0].price == Decimal("3500")
