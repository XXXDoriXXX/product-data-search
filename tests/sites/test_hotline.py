from datetime import UTC, datetime
from decimal import Decimal

from picklens.domain import Availability, FetchRequest, Intent, PriceKind
from picklens.identity.matcher import CandidateEvidence, decide_identity
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.sites.adapters.hotline import ADAPTER, nuxt_state, search_url
from tests.sites.helpers import fixture_client

DOMAIN = "hotline.ua"
FRIDGE_URL = "https://hotline.ua/ua/bt-holodilniki/samsung-rb38t600fsa/"
MULTI_OFFER_URL = "https://hotline.ua/ua/bt-holodilniki/samsung-rb38c676es9/"
MODEL = normalize_model("RB38T600FSA/UA", "Samsung")


def client() -> FixtureFetchClient:
    return fixture_client(
        DOMAIN,
        {
            FRIDGE_URL: "product_samsung-rb38t600fsa.html.gz",
            MULTI_OFFER_URL: "product_samsung-rb38c676es9.html.gz",
            search_url("RB38T600FSA"): "search_rb38t600fsa.html.gz",
        },
    )


def test_product_request_maps_to_ukrainian_page() -> None:
    request = ADAPTER.product_request("https://hotline.ua/bt-holodilniki/samsung-rb38t600fsa/?tab=reviews")
    assert request.url == FRIDGE_URL
    assert ADAPTER.product_request(FRIDGE_URL).url == FRIDGE_URL
    assert ADAPTER.is_product_url(FRIDGE_URL)
    assert ADAPTER.is_product_url("https://hotline.ua/bt-holodilniki/samsung-rb38t600fsa/")
    assert not ADAPTER.is_product_url("https://hotline.ua/ua/bt/holodilniki/")
    assert not ADAPTER.is_product_url("https://hotline.ua/ua/bt/holodilniki/296806/")
    assert not ADAPTER.is_product_url("https://hotline.ua/ua/sr/?q=RB38T600FSA")
    assert not ADAPTER.is_product_url("https://hotline.ua/ua/brands/samsung/")


async def test_extract_reads_specs_offers_and_reviews_from_nuxt_state() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(FRIDGE_URL))
    record = await ADAPTER.extract(FRIDGE_URL, page, fetch)
    assert record is not None
    assert record.extractor == "adapter:hotline:json"
    assert record.title == "Samsung RB38T600FSA"
    assert record.brand == "Samsung"
    assert record.model_strings == ["RB38T600FSA"]
    assert record.breadcrumbs[-2:] == ["Samsung", "RB38T600FSA"]
    specs = {s.label: s for s in record.specs}
    assert specs["Висота, см"].value == "203"
    assert specs["Загальний об'єм, л"].value == "385 (корисний)"
    assert specs["Загальний об'єм, л"].group == "Об'єми"
    assert specs["Рівень шуму, дБ"].value == "37"
    assert "vendor" not in specs
    assert "productOnVendorSite" not in specs
    assert len(record.offers) == 1
    offer = record.offers[0]
    assert offer.shop == "inSale"
    assert offer.price == Decimal("24696")
    assert offer.availability == Availability.IN_STOCK
    assert offer.condition == "new"
    assert offer.url == FRIDGE_URL
    assert len(record.reviews) == 3
    assert record.rating_value == 3.9
    assert record.rating_count == 3
    review = record.reviews[0]
    assert review.rating == 4.0
    assert review.published_at == datetime(2023, 3, 12, tzinfo=UTC)
    assert "Недоліки: Шумність" in review.text
    assert all("Lytvynchuk" not in r.text and "Yuri_Zh" not in r.text for r in record.reviews)
    decision = decide_identity(
        MODEL,
        CandidateEvidence(url=FRIDGE_URL, brand=record.brand, title=record.title, page_text=record.page_text),
    )
    assert decision.accepted


async def test_extract_keeps_every_shop_offer_and_barcode() -> None:
    fetch = client()
    page = await fetch.fetch(ADAPTER.product_request(MULTI_OFFER_URL))
    record = await ADAPTER.extract(MULTI_OFFER_URL, page, fetch)
    assert record is not None
    assert record.gtins == ["8806095545851"]
    assert len(record.offers) == 41
    shops = {o.shop: o.price for o in record.offers}
    assert shops["ФОКСТРОТ"] == Decimal("32299")
    assert shops["PointQ"] == Decimal("27780")
    assert min(o.price for o in record.offers if o.price) == Decimal("27780")


async def test_extract_falls_back_to_generic_without_nuxt_state() -> None:
    fetch = FixtureFetchClient({FRIDGE_URL: "<html><head><title>Hotline</title></head><body></body></html>"})
    page = await fetch.fetch(FetchRequest(url=FRIDGE_URL))
    record = await ADAPTER.extract(FRIDGE_URL, page, fetch)
    assert record is not None
    assert record.extractor != "adapter:hotline:json"


def test_nuxt_state_resolves_arguments_and_assignments() -> None:
    html = (
        '<script>window.__NUXT__=(function(a,b,c){c[0]="x\\u002Fy";'
        'return {k:a,"n":[b,c],o:Object.create(null),z:void 0,t:!0}}(1.5,"q",Array(1)));</script>'
    )
    assert nuxt_state(html) == {"k": 1.5, "n": ["q", ["x/y"]], "o": {}, "z": None, "t": True}
    assert nuxt_state("<script>window.__NUXT__=(function(a){return {k:new Map()}}(1));</script>") is None


async def test_search_reads_ssr_results() -> None:
    fetch = client()
    hits = await ADAPTER.search(MODEL, Intent.OFFERS, fetch)
    assert [r.url for r in fetch.requests] == [search_url("RB38T600FSA")]
    assert [h.url for h in hits] == [FRIDGE_URL]
    assert hits[0].title == "Samsung RB38T600FSA"
    assert hits[0].price == Decimal("24696")


async def test_search_keeps_only_titles_with_the_model() -> None:
    fetch = fixture_client(DOMAIN, {search_url("RB38T600FSA"): "search_rb38t6.html.gz"})
    hits = await ADAPTER.search(MODEL, Intent.SPECS, fetch)
    assert [h.title for h in hits] == ["Samsung RB38T600FSA"]


async def test_keyword_search_returns_all_products_with_offer_summary() -> None:
    fetch = fixture_client(DOMAIN, {search_url("пральна машина"): "keyword_washing_machine.html.gz"})
    listings = await ADAPTER.keyword_search("пральна машина", fetch, 100)
    assert len(listings) == 48
    assert all(
        item.url.startswith("https://hotline.ua/ua/bt-") and item.shop == "Hotline" for item in listings
    )
    assert all(item.price is not None and item.domain == DOMAIN for item in listings)
    first = listings[0]
    assert first.title == "Пральна машина автоматична LG F2Y2NS3WE"
    assert first.url == "https://hotline.ua/ua/bt-stiralnye-i-sushilnye-mashiny/lg-f2y2ns3we/"
    assert first.price == Decimal("15644")
    assert first.availability == Availability.IN_STOCK
    assert first.price_kind == PriceKind.FROM
    assert first.offers_count == 53
    assert first.details.startswith("ціни від 15644 до 18725 грн; завантаження білизни під час прання: 6 кг")
    titles = [item.title for item in listings]
    assert "Прально-сушильна машина автоматична LG F2R9FC2E" in titles
    assert len(await ADAPTER.keyword_search("пральна машина", fetch, 20)) == 20
