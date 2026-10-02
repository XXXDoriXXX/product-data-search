import re

import pytest
from tests.integration.test_api_auth import INITIALIZE, KEY, MCP_HEADERS
from tests.integration.test_call_log import AUTH, app_client, container, recorded

from picklens.service.container import Container

pytestmark = pytest.mark.db
__all__ = ["container"]

KEY_RE = re.compile(r"pl_[A-Za-z0-9_-]{30,}")


async def test_admin_creates_a_named_key_shown_once(container: Container) -> None:
    async with app_client(container) as (_, client):
        created = await client.post("/admin/keys", data={"name": "Олена"}, headers=AUTH)
        assert created.status_code == 200
        key = KEY_RE.search(created.text)
        assert key is not None
        assert f"/mcp/{key.group()}" in created.text
        listing = await client.get("/admin/keys", headers=AUTH)
        assert "Олена" in listing.text
        assert key.group() not in listing.text


async def test_user_key_searches_but_cannot_open_the_admin(container: Container) -> None:
    async with app_client(container) as (app, client):
        created = await client.post("/admin/keys", data={"name": "Тарас"}, headers=AUTH)
        match = KEY_RE.search(created.text)
        assert match is not None
        user = {"Authorization": f"Bearer {match.group()}"}
        assert (await client.get("/", headers=user)).status_code == 200
        assert (
            await client.post(f"/mcp/{match.group()}", json=INITIALIZE, headers=MCP_HEADERS)
        ).status_code == 200
        assert (await client.get("/admin", headers=user)).status_code == 403
        assert (await client.get("/admin/api/calls", headers=user)).status_code == 403
        calls = await recorded(app, client)
        assert any(c["client_name"] == "Тарас" for c in calls)


async def test_revoked_key_stops_working(container: Container) -> None:
    async with app_client(container) as (_, client):
        created = await client.post("/admin/keys", data={"name": "Тимчасовий"}, headers=AUTH)
        match = KEY_RE.search(created.text)
        assert match is not None
        user = {"Authorization": f"Bearer {match.group()}"}
        assert (await client.get("/", headers=user)).status_code == 200
        listing = await client.get("/admin/keys", headers=AUTH)
        key_id = re.search(r'action="/admin/keys/(\d+)/revoke"', listing.text)
        assert key_id is not None
        assert (await client.post(f"/admin/keys/{key_id.group(1)}/revoke", headers=AUTH)).status_code == 200
        assert (await client.get("/", headers=user)).status_code == 401
        assert (await client.get("/", headers={"Authorization": f"Bearer {KEY}"})).status_code == 200


async def test_admin_forms_reject_posts_from_other_sites(container: Container) -> None:
    async with app_client(container) as (_, client):
        foreign = {**AUTH, "Origin": "https://evil.example"}
        assert (await client.post("/admin/keys", data={"name": "x"}, headers=foreign)).status_code == 403
        no_origin = await client.post("/admin/keys", data={"name": "x"}, headers=AUTH)
        assert no_origin.status_code == 200
        same = {**AUTH, "Origin": "http://test"}
        assert (await client.post("/admin/keys", data={"name": "y"}, headers=same)).status_code == 200
        referer = {**AUTH, "Referer": "https://evil.example/page"}
        assert (await client.post("/admin/keys", data={"name": "z"}, headers=referer)).status_code == 403


async def test_connector_url_uses_the_configured_public_address(container: Container) -> None:
    container.settings = container.settings.model_copy(update={"public_url": "https://search.example.org"})
    async with app_client(container) as (_, client):
        created = await client.post(
            "/admin/keys", data={"name": "Ірина"}, headers={**AUTH, "Host": "attacker.example"}
        )
    match = KEY_RE.search(created.text)
    assert match is not None
    assert f"https://search.example.org/mcp/{match.group()}" in created.text
    assert "attacker.example" not in created.text
