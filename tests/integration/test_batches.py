import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
from tests.integration.test_call_log import AUTH, app_client
from tests.integration.test_orchestrator import fetch_fixtures, make_container

from pds.db.session import Database
from pds.domain import Intent
from pds.service import batches as batches_module
from pds.service.batches import BatchForbidden, BatchRequest, BatchService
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


async def test_a_batch_is_closed_when_its_last_items_finish_together(container: Container) -> None:
    async def answer(query: ProductQuery, intent: Intent | None, operation: str) -> ProductAnswer:
        raise ValueError("stop")

    batches = BatchService(container.db, answer, concurrency=8)
    request = BatchRequest(items=[ProductQuery(brand="Acme", model=f"M{n}") for n in range(8)])
    created = [await batches.create(request, OWNER) for _ in range(6)]
    await batches.drain()
    for batch in created:
        assert (await batches.status(batch.id, OWNER, admin=False)).finished_at is not None


def failing_first(call: Callable[..., Awaitable[Any]], failures: int) -> Callable[..., Awaitable[Any]]:
    left = failures

    async def flaky(*args: Any) -> Any:
        nonlocal left
        if left:
            left -= 1
            raise ConnectionError("the database system is starting up")
        return await call(*args)

    return flaky


async def wait_until_done(batches: BatchService, batch_id: Any) -> None:
    for _ in range(200):
        if (await batches.status(batch_id, OWNER, admin=False)).finished_at is not None:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the batch was not finished in 10 seconds")


@pytest.mark.parametrize("broken_call", ["recover", "claim"])
async def test_the_runner_works_again_after_the_database_was_not_ready(
    container: Container, monkeypatch: pytest.MonkeyPatch, broken_call: str
) -> None:
    monkeypatch.setattr(batches_module, "FIRST_RETRY_S", 0.01)
    batches = service(container)
    created = await batches.create(
        BatchRequest(items=[ProductQuery(brand="Samsung", model="RB38T600FSA/UA")]), OWNER
    )
    monkeypatch.setattr(batches, broken_call, failing_first(getattr(batches, broken_call), 2))
    runner = asyncio.create_task(batches.run_forever())
    await wait_until_done(batches, created.id)
    assert batches.working
    runner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await runner
    assert not batches.working


async def test_a_batch_survives_a_failed_look_up_of_its_operation(
    container: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    batches = service(container)
    created = await batches.create(
        BatchRequest(items=[ProductQuery(brand="Samsung", model="RB38T600FSA/UA")]), OWNER
    )
    monkeypatch.setattr(batches, "_operation", failing_first(batches._operation, 1))
    await batches.drain()
    status = await batches.status(created.id, OWNER, admin=False)
    assert (status.done, status.failed) == (1, 0)


async def test_the_pause_between_retries_doubles_up_to_the_limit(
    container: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    pauses: list[float] = []

    async def record(seconds: float) -> None:
        pauses.append(seconds)
        if len(pauses) == 7:
            raise asyncio.CancelledError

    batches = service(container)
    monkeypatch.setattr(batches, "recover", failing_first(batches.recover, 10))
    monkeypatch.setattr("pds.service.batches.asyncio.sleep", record)
    with pytest.raises(asyncio.CancelledError):
        await batches.run_forever()
    assert pauses == [1, 2, 4, 8, 16, 30, 30]


async def test_health_shows_a_runner_that_cannot_work_and_shutdown_stops_it(
    container: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(self: BatchService) -> int:
        raise ConnectionError("the database system is starting up")

    async with app_client(container) as (_, client):
        for _ in range(100):
            if (await client.get("/healthz/services")).json()["batches_working"]:
                break
            await asyncio.sleep(0.05)
        assert (await client.get("/healthz/services")).json()["batches_working"] is True
    monkeypatch.setattr(BatchService, "recover", broken)
    async with asyncio.timeout(10), app_client(container) as (_, client):
        await asyncio.sleep(0.1)
        assert (await client.get("/healthz/services")).json()["batches_working"] is False
