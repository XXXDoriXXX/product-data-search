import json
from decimal import Decimal
from typing import Any

from pds.domain import Availability, Intent
from pds.identity.matcher import CandidateEvidence, decide_identity
from pds.identity.normalizer import normalize_model
from pds.mocks import FixtureFetchClient
from pds.sites.adapters.olx import ADAPTER, mask_phones, search_url
from tests.sites.helpers import fixture_text

DOMAIN = "olx.ua"
NEW_URL = "https://www.olx.ua/d/uk/obyavlenie/prodam-pralnu-mashinu-indesit-ID11l2md.html"
USED_URL = "https://www.olx.ua/d/uk/obyavlenie/pralna-mashmna-bosch-wan28263ua-ID11dksF.html"
INDESIT = normalize_model("OMTWSE 61051 WK UA", "Indesit")
BOSCH = normalize_model("WAN28263UA", "Bosch")


def ad_page(api_item: dict[str, Any]) -> str:
    price = next((p["value"] for p in api_item["params"] if p["key"] == "price"), {})
    ad = {
        "url": api_item["url"],
        "title": api_item["title"],
        "description": api_item.get("description"),
        "status": api_item.get("status"),
        "location": {"cityName": ((api_item.get("location") or {}).get("city") or {}).get("name")},
        "price": {
            "displayValue": price.get("label"),
            "regularPrice": {"value": price.get("value"), "currencyCode": price.get("currency")},
        },
        "params": [
            {**p, "value": p["value"].get("label"), "normalizedValue": p["value"].get("key")}
            for p in api_item["params"]
            if p["key"] != "price"
        ],
    }
    state = json.dumps(json.dumps({"ad": {"ad": ad}}))
    return f"<html><body><script>window.__PRERENDERED_STATE__= {state};</script></body></html>"


def recorded_ad(name: str) -> str:
    return ad_page(json.loads(fixture_text(DOMAIN, name))["data"])


def client() -> FixtureFetchClient:
    return FixtureFetchClient(
        {
            NEW_URL: recorded_ad("offer_935923121.json.gz"),
            USED_URL: recorded_ad("offer_934086089.json.gz"),
            search_url("OMTWSE61051WK"): fixture_text(DOMAIN, "search_omtwse61051wk.json.gz"),
            search_url("WAN28263UA"): fixture_text(DOMAIN, "search_wan28263ua.json.gz"),
            search_url("RB38T600FSA"): fixture_text(DOMAIN, "search_rb38t600fsa.json.gz"),
            search_url("EW6SN406WI"): fixture_text(DOMAIN, "search_ew6sn406wi.json.gz"),
        }
    )


def test_an_ad_is_read_from_its_public_page() -> None:
    assert ADAPTER.searchable_for == {Intent.USED, Intent.OFFERS}
    assert ADAPTER.is_product_url(
        "https://www.olx.ua/d/obyavlenie/prodam-pralnu-mashinu-indesit-ID11l2md.html"
    )
    assert not ADAPTER.is_product_url("https://www.olx.ua/uk/list/q-WAN28263UA/")
    request = ADAPTER.product_request(USED_URL)
    assert request.url == USED_URL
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
    fetch = FixtureFetchClient({USED_URL: "<html><body><h1>x</h1></body></html>"})
    page = await fetch.fetch(ADAPTER.product_request(USED_URL))
    record = await ADAPTER.extract(USED_URL, page, fetch)
    assert record is None or record.extractor != "adapter:olx:json"


def test_mask_phones() -> None:
    assert mask_phones("Дзвоніть +38 (067) 123-45-67 після 18") == "Дзвоніть [телефон приховано] після 18"
    assert mask_phones("OMTWSE 61051 WK UA, 1000 об/хв") == "OMTWSE 61051 WK UA, 1000 об/хв"


CHAIR_URL = "https://www.olx.ua/d/uk/obyavlenie/krslo-kulik-system-ID11nqw6.html"


async def test_a_page_that_shows_another_ad_is_not_used() -> None:
    other = {
        "title": "Продається нежитлове приміщення — кафе «Дружба»",
        "url": "https://www.olx.ua/d/uk/obyavlenie/kafe-druzhba-ID11nqxk.html",
        "params": [],
    }
    fetch = FixtureFetchClient({CHAIR_URL: ad_page(other)})
    page = await fetch.fetch(ADAPTER.product_request(CHAIR_URL))
    assert await ADAPTER.extract(CHAIR_URL, page, fetch) is None


async def test_recorded_ad_page_gives_price_condition_and_city() -> None:
    url = "https://www.olx.ua/d/uk/obyavlenie/televzor-ergo-32jfq7510-32-dyuymi-ID11S8MY.html"
    fetch = FixtureFetchClient({url: fixture_text(DOMAIN, "page_943812668.html.gz")})
    record = await ADAPTER.extract(url, await fetch.fetch(ADAPTER.product_request(url)), fetch)
    assert record is not None
    assert record.title == "Телевізор ERGO 32JFQ7510 32 дюйми"
    assert record.brand == "Ergo"
    offer = record.offers[0]
    assert (offer.price, offer.currency, offer.condition, offer.city) == (
        Decimal("8000"),
        "UAH",
        "used",
        "Львів",
    )
    assert offer.availability == Availability.IN_STOCK
