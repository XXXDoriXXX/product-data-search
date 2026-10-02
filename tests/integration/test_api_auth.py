import base64
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from tests.integration.test_orchestrator import fetch_fixtures, make_container

from pds.api.main import create_app
from pds.db.session import Database
from pds.mcp_server import USER_AGENT, ApiBackend
from pds.service.container import Container

pytestmark = pytest.mark.db

KEY = "test-key-0123456789"


@pytest.fixture
async def container(db: Database) -> AsyncIterator[Container]:
    built = make_container(fetch_fixtures())
    yield built
    await built.close()


@asynccontextmanager
async def client_for(container: Container, api_keys: str) -> AsyncIterator[httpx.AsyncClient]:
    settings = container.settings.model_copy(update={"api_keys": api_keys})
    app = create_app(settings, container)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=60
        ) as client,
    ):
        yield client


async def _remember(captured: list[httpx.Request], request: httpx.Request) -> None:
    captured.append(request)


def basic(password: str) -> str:
    return "Basic " + base64.b64encode(f"any:{password}".encode()).decode()


async def test_every_route_except_health_needs_the_key(container: Container) -> None:
    async with client_for(container, KEY) as client:
        assert (await client.get("/healthz")).status_code == 200
        for path in ("/", "/docs", "/review", "/v1/search_listings?q=крісло"):
            response = await client.get(path)
            assert response.status_code == 401, path
            assert response.headers["www-authenticate"].startswith("Basic")
        denied = await client.post("/v1/fetch_page", json={"url": "https://example.com/"})
        assert denied.status_code == 401
        wrong = await client.get("/", headers={"Authorization": "Bearer nope"})
        assert wrong.status_code == 401


async def test_bearer_header_and_browser_login_are_accepted(container: Container) -> None:
    async with client_for(container, f"other-key,{KEY}") as client:
        assert (await client.get("/", headers={"Authorization": f"Bearer {KEY}"})).status_code == 200
        assert (await client.get("/", headers={"X-API-Key": KEY})).status_code == 200
        assert (await client.get("/", headers={"Authorization": basic(KEY)})).status_code == 200
        assert (await client.get("/", headers={"Authorization": basic("wrong")})).status_code == 401


async def test_without_configured_keys_the_api_stays_open(container: Container) -> None:
    async with client_for(container, "") as client:
        assert (await client.get("/")).status_code == 200


async def test_mcp_backend_sends_the_key(container: Container) -> None:
    async with client_for(container, KEY) as client:
        backend = ApiBackend("http://test", client=client, api_key=KEY)
        with pytest.raises(ValueError, match="invalid request"):
            await backend.post("/v1/fetch_page", {"url": "http://127.0.0.1:6379/"})
        captured: list[httpx.Request] = []
        client.event_hooks["request"].append(lambda request: _remember(captured, request))
        with pytest.raises(ValueError, match="invalid request"):
            await backend.post("/v1/fetch_page", {"url": "http://127.0.0.1:6379/"})
        assert captured[-1].headers["user-agent"] == USER_AGENT
        anonymous = ApiBackend("http://test", client=client)
        with pytest.raises(httpx.HTTPStatusError):
            await anonymous.post("/v1/fetch_page", {"url": "http://127.0.0.1:6379/"})
