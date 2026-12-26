import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from mcp import Client
from tests.integration.test_orchestrator import COMPARE, fetch_fixtures, make_container

from pds.api.main import create_app
from pds.db.session import Database
from pds.mcp_server import ApiBackend, build_server
from pds.search.budget import BudgetLedger, get_providers_config
from pds.service.container import Container
from pds.service.web_search import WebSearchService

pytestmark = pytest.mark.db


@pytest.fixture
async def container(db: Database) -> AsyncIterator[Container]:
    built = make_container(fetch_fixtures())
    yield built
    await built.close()


@asynccontextmanager
async def connect(container: Container) -> AsyncIterator[Client]:
    app = create_app(container.settings, container)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api", timeout=60) as http,
        Client(build_server(ApiBackend("http://api", client=http))) as client,
    ):
        yield client


def payload(result: object) -> dict[str, object]:
    structured = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
    if structured:
        return dict(structured)
    content = result.content
    return dict(json.loads(content[0].text))


async def test_mcp_lists_all_tools_with_guidance(container: Container) -> None:
    async with connect(container) as mcp_client:
        tools = {t.name: t for t in (await mcp_client.list_tools()).tools}
    assert set(tools) == {
        "search_product",
        "get_specs",
        "find_offers",
        "get_reviews",
        "submit_judgment",
        "submit_extraction",
        "search_listings",
        "fetch_page",
        "find_places",
        "web_search",
        "inspect_products",
        "research_guides",
        "watch_prices",
        "list_price_watches",
        "price_changes",
        "price_history",
        "stop_price_watch",
    }
    assert "needs_judgment" in (tools["search_product"].description or "")
    assert "unsure" in (tools["submit_judgment"].description or "")


async def test_mcp_offers_a_product_research_prompt(container: Container) -> None:
    async with connect(container) as mcp_client:
        prompts = {p.name for p in (await mcp_client.list_prompts()).prompts}
        assert "best_product_research" in prompts
        prompt = await mcp_client.get_prompt(
            "best_product_research", {"request": "крісло в сітку з підголовником до 4000 грн"}
        )
    text = prompt.messages[0].content.text
    assert "крісло в сітку з підголовником до 4000 грн" in text
    for step in ("research_guides", "search_listings", "inspect_products", "find_offers", "get_reviews"):
        assert step in text


async def test_mcp_search_product_and_judgment_round_trip(container: Container) -> None:
    async with connect(container) as mcp_client:
        await round_trip(mcp_client)


async def round_trip(mcp_client: Client) -> None:
    answer = payload(
        await mcp_client.call_tool("search_product", {"brand": "Samsung", "model": "RB38T600FSA/UA"})
    )
    assert answer["product"]["canonical_id"] == "samsung:RB38T600FSA"
    assert answer["specs"]
    assert all(spec["sources"] and "confidence" in spec for spec in answer["specs"])
    assert answer["offers"]
    assert answer["fetched_at"]
    judgment = next(j for j in answer["needs_judgment"] if j["candidate"].get("url") == COMPARE)
    result = payload(
        await mcp_client.call_tool(
            "submit_judgment",
            {"judgment_id": judgment["id"], "verdict": "different", "evidence": ["RB38T603FSA in title"]},
        )
    )
    assert result["status"] == "rejected"
    offers = payload(
        await mcp_client.call_tool("find_offers", {"brand": "Samsung", "model": "RB38T600FSA/UA"})
    )
    assert offers["freshness"]["served_from_cache"] is True
    assert offers["offers"]


async def test_mcp_web_search_and_places_reach_the_api(container: Container) -> None:
    budget = BudgetLedger(container.db, get_providers_config())
    container.web_search = WebSearchService([], budget, container.redis)
    async with connect(container) as mcp_client:
        found = payload(await mcp_client.call_tool("web_search", {"query": "піца Калуш"}))
        nowhere = await mcp_client.call_tool("find_places", {"query": "піца"})
    assert (found["results"], found["partial"]) == ([], True)
    assert "city or lat and lng are required" in nowhere.content[0].text
