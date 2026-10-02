from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from tests.integration.test_orchestrator import COMPARE, fetch_fixtures, make_container

from picklens.api.main import create_app
from picklens.db.session import Database
from picklens.service.container import Container

pytestmark = pytest.mark.db


@pytest.fixture
async def container(db: Database) -> AsyncIterator[Container]:
    built = make_container(fetch_fixtures())
    yield built
    await built.close()


@asynccontextmanager
async def client_for(container: Container) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(container.settings, container)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=60
        ) as client,
    ):
        yield client


async def test_search_page_renders_form_with_csp(container: Container) -> None:
    async with client_for(container) as client:
        page = await client.get("/")
    assert page.status_code == 200
    assert 'hx-get="/ui/search"' in page.text
    assert 'name="model"' in page.text
    assert "script-src https://cdn.jsdelivr.net" in page.headers["content-security-policy"]


async def test_search_results_show_specs_offers_reviews_and_judgments(container: Container) -> None:
    async with client_for(container) as client:
        results = await client.get("/ui/search", params={"brand": "Samsung", "model": "RB38T600FSA/UA"})
        assert results.status_code == 200
        body = results.text
        assert "Samsung RB38T600FSA/UA" in body
        assert "Характеристики" in body
        assert "Пропозиції" in body
        assert "Відгуки" in body
        assert "hotline.ua" in body
        assert "Потрібне рішення" in body
        assert COMPARE in body
        judgment_id = body.split('hx-post="/ui/judgment/', 1)[1].split('"', 1)[0]
        decided = await client.post(f"/ui/judgment/{judgment_id}", data={"verdict": "different"})
        assert "інша модель" in decided.text
        again = await client.post(f"/ui/judgment/{judgment_id}", data={"verdict": "same"})
        assert "вже ухвалено" in again.text


async def test_search_without_model_or_query_explains_what_is_missing(container: Container) -> None:
    async with client_for(container) as client:
        results = await client.get("/ui/search", params={"brand": "Samsung", "model": " "})
    assert "Вкажіть модель" in results.text


async def test_free_text_query_is_parsed(container: Container) -> None:
    async with client_for(container) as client:
        results = await client.get("/ui/search", params={"query": "характеристики Samsung RB38T600FSA/UA"})
    assert "samsung:RB38T600FSA" in results.text


async def test_query_without_model_code_explains_scope_in_ukrainian(container: Container) -> None:
    async with client_for(container) as client:
        results = await client.get("/ui/search", params={"query": "Керамічна чашка ABC Володимир Зеленський"})
    body = results.text
    assert "Не вдалося розпізнати код моделі" in body
    assert "пошук не виконувався" in body
    assert "model code not recognized" not in body
    assert "з бази" not in body


async def test_any_product_mode_and_switch_button(container: Container) -> None:
    async with client_for(container) as client:
        page = await client.get("/")
        assert 'value="any"' in page.text
        unrecognized = await client.get("/ui/search", params={"query": "Крісло офісне", "intent": "used"})
        assert "Шукати як звичайний товар" in unrecognized.text
        assert """hx-vals='{"intent": "used", "mode": "any", "query": """ in unrecognized.text
        listings = await client.get("/ui/search", params={"mode": "any", "query": "Крісло офісне"})
        assert "без перевірки моделі" in listings.text
        empty = await client.get("/ui/search", params={"mode": "any", "query": " "})
        assert "Опишіть товар словами" in empty.text


async def test_page_view_rejects_private_addresses(container: Container) -> None:
    async with client_for(container) as client:
        page = await client.get("/ui/page", params={"url": "http://localhost:5432/"})
    assert page.status_code == 200
    assert "Цю адресу відкрити не можна" in page.text


async def test_api_fetch_page_rejects_private_addresses(container: Container) -> None:
    async with client_for(container) as client:
        response = await client.post("/v1/fetch_page", json={"url": "http://127.0.0.1:6379/"})
    assert response.status_code == 422
