from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI
from tests.integration.test_api_auth import INITIALIZE, KEY, MCP_HEADERS
from tests.integration.test_orchestrator import fetch_fixtures, make_container

from picklens.api.main import create_app
from picklens.db.session import Database
from picklens.service.container import Container

pytestmark = pytest.mark.db

AUTH = {"Authorization": f"Bearer {KEY}"}


@pytest.fixture
async def container(db: Database) -> AsyncIterator[Container]:
    built = make_container(fetch_fixtures())
    yield built
    await built.close()


@asynccontextmanager
async def app_client(container: Container) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient]]:
    app = create_app(container.settings.model_copy(update={"api_keys": KEY}), container)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            timeout=60,
            headers={"User-Agent": "Claude-User", "CF-Connecting-IP": "203.0.113.7"},
        ) as client,
    ):
        yield app, client


async def recorded(app: FastAPI, client: httpx.AsyncClient, **params: str) -> list[dict[str, object]]:
    await app.state.call_recorder.flush()
    response = await client.get("/admin/api/calls", params=params, headers=AUTH)
    assert response.status_code == 200
    calls: list[dict[str, object]] = response.json()["calls"]
    return calls


async def test_mcp_tool_call_and_its_inner_api_call_are_recorded_and_linked(container: Container) -> None:
    async with app_client(container) as (app, client):
        await client.post(f"/mcp/{KEY}", json=INITIALIZE, headers=MCP_HEADERS)
        await client.post(
            f"/mcp/{KEY}",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "fetch_page", "arguments": {"url": "http://127.0.0.1:6379/"}},
            },
            headers=MCP_HEADERS,
        )
        calls = await recorded(app, client)
        tool_call = next(c for c in calls if c["tool"] == "fetch_page")
        assert tool_call["channel"] == "mcp"
        assert tool_call["path"] == "/mcp/***"
        assert tool_call["is_error"] is True
        assert "invalid request" in str(tool_call["error"])
        assert tool_call["user_agent"] == "Claude-User"
        assert tool_call["client_ip"] == "203.0.113.7"
        assert tool_call["client_key"]
        assert KEY not in str(tool_call["client_key"])
        assert any(c["tool"] == "initialize" for c in calls)

        detail = (await client.get(f"/admin/api/calls/{tool_call['call_id']}", headers=AUTH)).json()
        assert '"url": "http://127.0.0.1:6379/"' in detail["request_body"].replace('":"', '": "')
        assert detail["children"][0]["path"] == "/v1/fetch_page"
        assert detail["children"][0]["status"] == 422
        assert KEY not in str(detail)


async def test_failed_auth_is_recorded_without_bodies_and_admin_pages_are_not(container: Container) -> None:
    async with app_client(container) as (app, client):
        await client.post("/v1/fetch_page", json={"url": "https://example.com/"})
        await client.get("/admin", headers=AUTH)
        calls = await recorded(app, client)
    denied = next(c for c in calls if c["path"] == "/v1/fetch_page")
    assert denied["status"] == 401
    assert denied["client_key"] is None
    assert all(not str(c["path"]).startswith("/admin") for c in calls)


async def test_admin_lists_filters_and_renders_calls(container: Container) -> None:
    async with app_client(container) as (app, client):
        await client.get("/v1/search_listings", params={"q": "крісло офісне"}, headers=AUTH)
        await client.post("/v1/fetch_page", json={"url": "http://127.0.0.1:1/"}, headers=AUTH)
        errors = await recorded(app, client, errors="true")
        assert [c["path"] for c in errors] == ["/v1/fetch_page"]
        found = await recorded(app, client, q="крісло")
        assert [c["path"] for c in found] == ["/v1/search_listings"]
        page = await client.get("/admin", headers=AUTH)
        assert page.status_code == 200
        assert "/v1/search_listings" in page.text
        detail = await client.get(f"/admin/calls/{found[0]['call_id']}", headers=AUTH)
        assert detail.status_code == 200
        assert "крісло офісне" in detail.text
