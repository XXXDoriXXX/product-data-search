import asyncio
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update
from tests.integration.test_call_log import AUTH, app_client
from tests.integration.test_orchestrator import fetch_fixtures, make_container

from pds.db.models import Batch
from pds.db.session import Database
from pds.domain import Intent
from pds.service.batches import RETENTION, BatchForbidden, BatchNotFound, BatchRequest, BatchService
from pds.service.container import Container
from pds.service.schemas import Freshness, ProductAnswer, ProductQuery

pytestmark = pytest.mark.db

OWNER = "owner-fp"
STRANGER = "stranger-fp"


@pytest.fixture
async def container(db: Database) -> AsyncIterator[Container]:
    built = make_container(fetch_fixtures())
    yield built
    await built.close()


def service(container: Container, concurrency: int = 2) -> BatchService:
    async def answer(query: ProductQuery, intent: Intent | None, operation: str) -> ProductAnswer:
        if query.model == "BROKEN":
            raise RuntimeError("upstream exploded")
        return await container.products.answer(query.model_copy(update={"intent": intent}), operation)

    return BatchService(container.db, answer, concurrency=concurrency)


async def test_a_batch_runs_in_the_background_and_returns_answers_in_order(container: Container) -> None:
    batches = service(container)
    created = await batches.create(
        BatchRequest(
            items=[
                ProductQuery(brand="Samsung", model="RB38T600FSA/UA"),
                ProductQuery(brand="Acme", model="BROKEN"),
                ProductQuery(brand="Samsung", model="RB38T600FSA/UA"),
            ]
        ),
        OWNER,
    )
    assert created.total == 3
    assert created.pending == 3
    await batches.drain()
    status = await batches.status(created.id, OWNER, admin=False)
    assert (status.done, status.failed, status.pending, status.running) == (2, 1, 0, 0)
    assert status.finished_at is not None
    results = await batches.results(created.id, OWNER, admin=False, offset=0, limit=10)
    assert [item.position for item in results.items] == [0, 1, 2]
    first = results.items[0]
    assert first.status == "done"
    assert first.answer is not None
    assert first.answer.product is not None
    assert first.answer.product.canonical_id == "samsung:RB38T600FSA"
    assert first.answer.offers
    assert results.items[1].status == "failed"
    assert results.items[1].error == "internal error (RuntimeError); see the call journal"
    assert results.next_offset is None


async def test_only_the_owner_or_an_admin_can_read_a_batch(container: Container) -> None:
    batches = service(container)
    created = await batches.create(BatchRequest(items=[ProductQuery(brand="Samsung", model="X1")]), OWNER)
    with pytest.raises(BatchForbidden):
        await batches.status(created.id, STRANGER, admin=False)
    with pytest.raises(BatchForbidden):
        await batches.results(created.id, STRANGER, admin=False, offset=0, limit=10)
    assert (await batches.status(created.id, STRANGER, admin=True)).total == 1


async def test_items_left_running_by_a_crash_are_picked_up_again(container: Container) -> None:
    batches = service(container)
    created = await batches.create(
        BatchRequest(items=[ProductQuery(brand="Samsung", model="RB38T600FSA/UA")]), OWNER
    )
    claimed = await batches.claim(1)
    assert len(claimed) == 1
    await batches.recover()
    await batches.drain()
    status = await batches.status(created.id, OWNER, admin=False)
    assert status.done == 1


async def test_the_runner_respects_its_concurrency(container: Container) -> None:
    running = 0
    peak = 0

    async def slow(query: ProductQuery, intent: Intent | None, operation: str) -> ProductAnswer:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.05)
        running -= 1
        return ProductAnswer(
            query=query,
            product=None,
            confidence=0.0,
            freshness=Freshness(served_from_cache=True),
            total_cost_usd=0.0,
            trace_id="t",
        )

    batches = BatchService(container.db, slow, concurrency=3)
    await batches.create(
        BatchRequest(items=[ProductQuery(brand="Samsung", model=f"M{n}") for n in range(9)]), OWNER
    )
    await batches.drain()
    assert peak == 3


async def test_batches_over_http_run_in_the_background_and_stay_private(container: Container) -> None:
    async with app_client(container) as (_, client):
        created = await client.post("/admin/keys", data={"name": "Інший магазин"}, headers=AUTH)
        other = re.search(r"pds_[A-Za-z0-9_-]{30,}", created.text)
        assert other is not None
        started = await client.post(
            "/v1/batches",
            json={"items": [{"brand": "Samsung", "model": "RB38T600FSA/UA"}, {"gtin": "4006381333931"}]},
            headers=AUTH,
        )
        assert started.status_code == 202
        batch_id = started.json()["id"]
        for _ in range(100):
            status = (await client.get(f"/v1/batches/{batch_id}", headers=AUTH)).json()
            if status["finished_at"]:
                break
            await asyncio.sleep(0.1)
        assert (status["done"], status["failed"]) == (2, 0)
        page = (await client.get(f"/v1/batches/{batch_id}/results", params={"limit": 1}, headers=AUTH)).json()
        assert page["items"][0]["answer"]["offers"]
        assert page["next_offset"] == 1
        rest = (
            await client.get(f"/v1/batches/{batch_id}/results", params={"offset": 1}, headers=AUTH)
        ).json()
        assert any("no page carrying barcode" in w for w in rest["items"][0]["answer"]["warnings"])
        foreign = {"Authorization": f"Bearer {other.group()}"}
        assert (await client.get(f"/v1/batches/{batch_id}", headers=foreign)).status_code == 404
        assert (await client.post("/v1/batches", json={"items": []}, headers=AUTH)).status_code == 422


async def test_old_finished_batches_are_deleted_and_unfinished_ones_stay(container: Container) -> None:
    batches = service(container)
    request = BatchRequest(items=[ProductQuery(brand="Acme", model="BROKEN")])
    old, fresh = await batches.create(request, OWNER), await batches.create(request, OWNER)
    await batches.drain()
    stuck = await batches.create(request, OWNER)
    async with container.db.session() as session:
        await session.execute(
            update(Batch)
            .where(Batch.id.in_([old.id, stuck.id]))
            .values(created_at=datetime.now(UTC) - RETENTION - timedelta(hours=1))
        )
    assert await batches.delete_expired() == 1
    with pytest.raises(BatchNotFound):
        await batches.status(old.id, OWNER, admin=False)
    assert (await batches.status(fresh.id, OWNER, admin=False)).finished_at is not None
    assert (await batches.status(stuck.id, OWNER, admin=False)).pending == 1


async def test_a_batch_is_closed_when_its_last_items_finish_together(container: Container) -> None:
    async def answer(query: ProductQuery, intent: Intent | None, operation: str) -> ProductAnswer:
        raise ValueError("stop")

    batches = BatchService(container.db, answer, concurrency=8)
    request = BatchRequest(items=[ProductQuery(brand="Acme", model=f"M{n}") for n in range(8)])
    created = [await batches.create(request, OWNER) for _ in range(6)]
    await batches.drain()
    for batch in created:
        assert (await batches.status(batch.id, OWNER, admin=False)).finished_at is not None
