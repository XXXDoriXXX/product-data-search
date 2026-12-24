from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from tests.integration.test_call_log import AUTH, app_client
from tests.integration.test_orchestrator import fetch_fixtures, make_container

from pds.calls.clients import clients_health
from pds.db.models import ApiCall
from pds.db.session import Database
from pds.service.container import Container

pytestmark = pytest.mark.db

NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)


@pytest.fixture
async def container(db: Database) -> AsyncIterator[Container]:
    built = make_container(fetch_fixtures())
    yield built
    await built.close()


def call(client: str, at: datetime, number: int, failed: bool = False) -> ApiCall:
    return ApiCall(
        call_id=f"{client}-{number}",
        created_at=at,
        channel="api",
        method="GET",
        path="/v1/search",
        tool="/v1/search",
        status=500 if failed else 200,
        is_error=failed,
        duration_ms=1,
        client_key=client,
        request_body="",
        response_body="",
        response_truncated=False,
    )


async def save(db: Database, client: str, every: timedelta, days: int, until: datetime) -> None:
    async with db.session() as session:
        session.add_all(call(client, until - every * n, n) for n in range(int(timedelta(days=days) / every)))


async def test_only_a_regular_service_that_fell_silent_is_reported(container: Container) -> None:
    db = container.db
    await save(db, "hourly-gone", timedelta(hours=1), 10, NOW - timedelta(hours=5))
    await save(db, "hourly-fine", timedelta(hours=1), 10, NOW - timedelta(hours=2))
    await save(db, "twice-a-day", timedelta(hours=12), 10, NOW - timedelta(hours=20))
    await save(db, "new", timedelta(hours=1), 2, NOW - timedelta(hours=9))
    health = {c.client_key: c for c in await clients_health(db, {"hourly-gone": "Магазин"}, NOW)}
    assert {key: c.state for key, c in health.items()} == {
        "hourly-gone": "silent",
        "hourly-fine": "ok",
        "twice-a-day": "ok",
        "new": "ok",
    }
    assert health["hourly-gone"].name == "Магазин"
    assert health["hourly-gone"].silence_limit_hours == 4
    assert health["new"].silence_limit_hours is None


async def test_a_service_that_gets_mostly_errors_is_reported(container: Container) -> None:
    async with container.db.session() as session:
        for n in range(6):
            session.add(call("broken", NOW - timedelta(minutes=n), n, failed=n < 3))
            session.add(call("fine", NOW - timedelta(minutes=n), n, failed=n < 2))
    states = {c.client_key: c.state for c in await clients_health(container.db, {}, NOW)}
    assert states == {"broken": "failing", "fine": "ok"}


async def test_the_page_is_only_for_the_admin(container: Container) -> None:
    async with app_client(container) as (app, client):
        await client.get("/v1/metrics/fetch", headers=AUTH)
        await app.state.call_recorder.flush()
        page = await client.get("/admin/clients", headers=AUTH)
        assert page.status_code == 200
        assert "працює" in page.text
        assert (await client.get("/admin/api/clients", headers=AUTH)).json()[0]["state"] == "ok"
        assert (await client.get("/admin/clients")).status_code in (401, 403)


async def test_the_public_summary_has_counts_and_no_names_or_keys(container: Container) -> None:
    await save(container.db, "gone", timedelta(hours=1), 10, datetime.now(UTC) - timedelta(hours=9))
    async with app_client(container) as (_, client):
        answer = (await client.get("/healthz/services")).json()
        assert answer.pop("checked_at")
        assert isinstance(answer.pop("batches_working"), bool)
        assert answer == {"services": 1, "silent": 1, "failing": 0}
