import gzip
import json
from collections.abc import AsyncIterator
from pathlib import Path

import fakeredis
import httpx
import pytest
from sqlalchemy import select
from tests.conftest import TEST_DATABASE_URL

from picklens.api.main import create_app
from picklens.config import Settings
from picklens.db.models import PendingTask, RequestLog
from picklens.db.session import Database
from picklens.domain import Intent, SearchHit, Verdict
from picklens.llm.base import IdentityAnswer
from picklens.mocks import FixtureFetchClient, ScriptedLLMProvider, StaticSearchProvider
from picklens.service.container import Container, build_container
from picklens.service.schemas import ProductQuery
from picklens.sites.adapters.rozetka import CHARACTERISTIC_API, COMMENTS_API, MAIN_API, SEARCH_API, api_url

pytestmark = pytest.mark.db
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"

HOTLINE = "https://hotline.ua/ua/bt-holodilniki/samsung-rb38t600fsa/"
BRAIN = "https://brain.com.ua/ukr/Holodilnik_Samsung_RB38T600FSA_UA-p848830.html"
ROZETKA = "https://bt.rozetka.com.ua/ua/samsung_rb38t600fsa_ua/p330272713/"
SAMSUNG = "https://www.samsung.com/ua/refrigerators/bottom-mount-freezer/rb38t600fsa-ua/"
COMPARE = "https://ek.ua/ua/cmp/98355/rb38t600fsa-vs-rb38t603fsa/"
NEIGHBOUR = "https://comfy.ua/ua/holodil-nik-samsung-rb38t603fsa-ua.html"
PLAIN_SHOP = "https://tehnoshop.ua/samsung-rb38t600fsa-ua"

SAMSUNG_HTML = (
    """<!doctype html><html><head><title>RB38T600FSA/UA | Samsung Україна</title>
<script type="application/ld+json">{"@context": "https://schema.org", "@type": "Product",
 "name": "Холодильник Samsung RB38T600FSA/UA", "brand": {"@type": "Brand", "name": "Samsung"},
 "mpn": "RB38T600FSA/UA", "gtin13": "8806090962172"}</script></head>
<body><h1>RB38T600FSA/UA</h1><div class="spec-table"><table>
<tr><th>Загальний об'єм</th><td>390 л</td></tr>
<tr><th>Висота</th><td>2030 мм</td></tr>
<tr><th>Ширина</th><td>595 мм</td></tr>
<tr><th>Глибина</th><td>658 мм</td></tr>
<tr><th>Рівень шуму</th><td>37 дБ</td></tr>
</table></div>"""
    + "<p>"
    + "Опис " * 200
    + "</p></body></html>"
)
COMPARE_HTML = (
    "<!doctype html><html><head><title>Порівняння RB38T600FSA vs RB38T603FSA</title></head><body>"
    "<h1>Порівняння RB38T600FSA vs RB38T603FSA</h1>" + "<p>" + "Текст " * 200 + "</p></body></html>"
)
PLAIN_HTML = (
    "<!doctype html><html><head><title>Холодильник Samsung RB38T600FSA/UA — Техношоп</title></head><body>"
    "<h1>Холодильник Samsung RB38T600FSA/UA</h1><div>Ціна: 24 150 грн. В наявності.</div>"
    "<div>Об'єм морозильної камери — 114 л, клас енергоспоживання A+.</div>"
    + "<p>"
    + "Слово " * 200
    + "</p></body></html>"
)


def gz(path: Path) -> str:
    return gzip.decompress(path.read_bytes()).decode("utf-8")


def fetch_fixtures() -> FixtureFetchClient:
    rozetka = FIXTURES / "sites" / "rozetka.com.ua"
    return FixtureFetchClient(
        {
            HOTLINE: gz(FIXTURES / "pages" / "hotline_rb38t600fsa.html.gz"),
            BRAIN: gz(FIXTURES / "pages" / "brain_rb38t600fsa.html.gz"),
            SAMSUNG: SAMSUNG_HTML,
            COMPARE: COMPARE_HTML,
            PLAIN_SHOP: PLAIN_HTML,
            api_url(SEARCH_API, text="RB38T600FSA"): gz(rozetka / "search_rb38t600fsa.json.gz"),
            api_url(MAIN_API, goodsId="330272713"): gz(rozetka / "main_330272713.json.gz"),
            api_url(CHARACTERISTIC_API, goodsId="330272713"): gz(
                rozetka / "characteristic_330272713.json.gz"
            ),
            api_url(COMMENTS_API, goods="330272713", page=1, sort="date", limit=10): gz(
                rozetka / "comments_330272713.json.gz"
            ),
        }
    )


def serp_hits(query: str) -> list[SearchHit]:
    pages = [
        (HOTLINE, "Samsung RB38T600FSA"),
        (BRAIN, "Холодильник Samsung RB38T600FSA/UA"),
        (ROZETKA, "Двокамерний холодильник Samsung RB38T600FSA/UA"),
        (SAMSUNG, "RB38T600FSA/UA | Samsung Україна"),
        (COMPARE, "Порівняння RB38T600FSA vs RB38T603FSA"),
        (NEIGHBOUR, "Холодильник Samsung RB38T603FSA/UA"),
        (PLAIN_SHOP, "Холодильник Samsung RB38T600FSA/UA"),
    ]
    return [SearchHit(url=u, title=t, provider="searxng", rank=i) for i, (u, t) in enumerate(pages, start=1)]


def make_container(fetch: FixtureFetchClient) -> Container:
    settings = Settings(database_url=TEST_DATABASE_URL, min_valid_sources=3, fetch_concurrency=4)
    return build_container(
        settings,
        fetch=fetch,
        serp_providers=[StaticSearchProvider("searxng", serp_hits)],
        redis=fakeredis.FakeAsyncRedis(),
    )


@pytest.fixture
def fetch() -> FixtureFetchClient:
    return fetch_fixtures()


@pytest.fixture
async def container(db: Database, fetch: FixtureFetchClient) -> AsyncIterator[Container]:
    built = make_container(fetch)
    yield built
    await built.close()


async def test_full_answer_with_provenance_judgments_and_cache(
    container: Container, fetch: FixtureFetchClient
) -> None:
    query = ProductQuery(brand="Samsung", model="RB38T600FSA/UA")
    answer = await container.products.answer(query)

    assert answer.product is not None
    assert answer.product.canonical_id == "samsung:RB38T600FSA"
    assert answer.product.gtins == ["08806090962172"]
    specs = {s.key: s for s in answer.specs}
    assert specs["volume_total"].value == "390"
    assert {s.domain for s in specs["volume_total"].sources} >= {"samsung.com", "rozetka.com.ua"}
    assert specs["height"].value_num == 203
    assert all(s.sources and s.sources[0].fetched_at for s in answer.specs)
    domains = {o.domain for o in answer.offers}
    assert {"hotline.ua", "brain.com.ua", "rozetka.com.ua"} <= domains
    assert {o.source_type for o in answer.offers if o.domain == "hotline.ua"} == {"aggregator"}
    assert {o.source_type for o in answer.offers if o.domain == "rozetka.com.ua"} == {"top_retailer"}
    assert all(o.price is not None and o.checked_at for o in answer.offers)
    assert answer.reviews
    assert all("Мінін" not in r.text for r in answer.reviews)
    assert "comfy.ua" not in {s.domain for s in answer.sources}

    kinds = {(j.kind, j.candidate.get("url")) for j in answer.needs_judgment}
    assert ("identity", COMPARE) in kinds
    assert ("extraction", PLAIN_SHOP) in kinds
    assert not answer.freshness.served_from_cache
    assert answer.total_cost_usd == 0.0

    requests_before = len(fetch.requests)
    cached = await container.products.answer(query)
    assert cached.freshness.served_from_cache
    assert len(fetch.requests) == requests_before
    assert {s.key for s in cached.specs} == {s.key for s in answer.specs}

    compare = next(j for j in answer.needs_judgment if j.kind == "identity")
    assert compare.candidate["title"] == "Порівняння RB38T600FSA vs RB38T603FSA"
    result = await container.products.submit_judgment(compare.id, "different", ["two models in title"])
    assert result.status == "rejected"
    again = await container.products.submit_judgment(compare.id, "same", [])
    assert again.status == "already_resolved"

    extraction = next(j for j in answer.needs_judgment if j.kind == "extraction")
    assert extraction.page_markdown is not None
    assert "24 150" in extraction.page_markdown
    stored = await container.products.submit_extraction(
        extraction.id,
        {
            "title": "Холодильник Samsung RB38T600FSA/UA",
            "model": "RB38T600FSA/UA",
            "specs": [
                {"label": "Об'єм морозильної камери", "value": "114 л"},
                {"label": "Рівень шуму", "value": "31 дБ"},
            ],
            "price": "24 150 грн",
            "availability": "В наявності",
        },
    )
    assert stored.status == "stored"
    assert stored.facts_stored == 1
    offers_query = ProductQuery(brand="Samsung", model="RB38T600FSA/UA", intent=Intent.OFFERS)
    after = await container.products.answer(offers_query)
    assert any(o.domain == "tehnoshop.ua" and str(o.price) == "24150.00" for o in after.offers)
    assert after.needs_judgment == []

    async with container.db.session() as session:
        logs = (await session.execute(select(RequestLog))).scalars().all()
        open_tasks = (
            (await session.execute(select(PendingTask).where(PendingTask.status == "open"))).scalars().all()
        )
    assert len(logs) == 3
    assert open_tasks == []


async def test_server_side_llm_resolves_judgments_without_agent(
    db: Database, fetch: FixtureFetchClient
) -> None:
    built = make_container(fetch)
    llm = ScriptedLLMProvider(
        identity=lambda q: IdentityAnswer(verdict=Verdict.DIFFERENT, evidence=["comparison"])
    )
    built.products._llm = llm
    answer = await built.products.answer(
        ProductQuery(brand="Samsung", model="RB38T600FSA/UA", intent=Intent.SPECS)
    )
    await built.close()
    assert llm.identity_calls
    assert all(j.kind != "identity" for j in answer.needs_judgment)


async def test_unrecognized_model_returns_warning(container: Container) -> None:
    answer = await container.products.answer(ProductQuery(query="найкращий холодильник"))
    assert answer.product is None
    assert answer.warnings


async def test_http_api_exposes_operations(container: Container) -> None:
    app = create_app(container.settings, container)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        health = await client.get("/healthz")
        assert health.json() == {"status": "ok"}
        response = await client.get("/v1/search", params={"q": "характеристики Samsung RB38T600FSA/UA"})
        assert response.status_code == 200
        body = response.json()
        assert body["product"]["canonical_id"] == "samsung:RB38T600FSA"
        assert body["query"]["query"].startswith("характеристики")
        assert body["specs"]
        assert body["offers"] == []
        bad = await client.post("/v1/get_specs", json={"brand": "Samsung"})
        assert bad.status_code == 422
        missing = await client.post("/v1/submit_judgment", json={"judgment_id": "nope", "verdict": "same"})
        assert missing.json()["status"] == "not_found"
        review = await client.get("/review")
        assert review.status_code == 200
        metrics = await client.get("/v1/metrics/fetch")
        assert metrics.status_code == 200
    assert json.loads(response.text)["trace_id"]


async def test_barcode_alone_finds_a_known_model_and_explains_an_unknown_one(container: Container) -> None:
    await container.products.answer(ProductQuery(brand="Samsung", model="RB38T600FSA/UA"))
    app = create_app(container.settings, container)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=60
        ) as client,
    ):
        known = (await client.post("/v1/find_offers", json={"gtin": "8806090962172"})).json()
        unknown = (await client.post("/v1/find_offers", json={"gtin": "4006381333931"})).json()
        invalid = await client.post("/v1/find_offers", json={})
    assert known["product"]["canonical_id"] == "samsung:RB38T600FSA"
    assert known["offers"]
    assert any("taken from barcode" in w for w in known["warnings"])
    assert unknown["product"] is None
    assert any("no page carrying barcode 4006381333931" in w for w in unknown["warnings"])
    assert invalid.status_code == 422
