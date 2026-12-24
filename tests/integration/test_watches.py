import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from mcp import Client
from sqlalchemy import select, update
from tests.integration.test_call_log import AUTH, app_client
from tests.integration.test_mcp import connect, payload
from tests.integration.test_orchestrator import fetch_fixtures, make_container

from pds.db.models import ApiKey, PriceWatch
from pds.db.session import Database
from pds.domain import Intent
from pds.service import watches as watches_module
from pds.service.container import Container
from pds.service.schemas import Freshness, OfferOut, ProductAnswer, ProductQuery
from pds.service.watches import WatchNotFound, WatchRequest, WatchService, WatchTarget

pytestmark = pytest.mark.db

OWNER = "owner-fp"
STRANGER = "stranger-fp"
START = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.fixture
async def container(db: Database) -> AsyncIterator[Container]:
    built = make_container(fetch_fixtures())
    yield built
    await built.close()


class Market:
    def __init__(self) -> None:
        self.day = 0
        self.prices: dict[str, int] = {}
        self.broken = False

    async def answer(self, query: ProductQuery, intent: Intent | None, operation: str) -> ProductAnswer:
        if self.broken:
            raise RuntimeError("upstream exploded")
        return ProductAnswer(
            query=query,
            product=None,
            offers=[
                OfferOut(
                    shop=shop,
                    domain=shop,
                    source_type="shop",
                    price=Decimal(price),
                    currency="UAH",
                    availability="in_stock",
                    condition="new",
                    url=f"https://{shop}/p",
                    checked_at=START + timedelta(days=self.day),
                    confidence=1.0,
                    identity="exact",
                    extractor="test",
                    sources=[],
                )
                for shop, price in self.prices.items()
            ],
            confidence=1.0,
            freshness=Freshness(served_from_cache=False),
            total_cost_usd=0.0,
            trace_id="t",
        )


def service(container: Container, market: Market) -> WatchService:
    return WatchService(container.db, market.answer, container.pages.open, 1, [OWNER, STRANGER])


async def check_again(container: Container, watches: WatchService) -> None:
    async with container.db.session() as session:
        await session.execute(update(PriceWatch).values(next_check_at=datetime.now(UTC)))
    assert await watches.drain() == 1


KETTLE = WatchRequest(items=[WatchTarget(brand="Bosch", model="TWK3A011")])


async def test_only_changes_are_stored_and_a_silent_shop_is_not_a_change(container: Container) -> None:
    market = Market()
    watches = service(container, market)
    [watch] = await watches.create(KETTLE, OWNER)

    market.prices = {"a.ua": 1000, "b.ua": 1100}
    assert await watches.drain() == 1
    assert await watches.drain() == 0

    market.day, market.prices = 1, {"a.ua": 1000}
    await check_again(container, watches)
    market.day, market.prices = 2, {"a.ua": 900, "b.ua": 1100}
    await check_again(container, watches)

    history = await watches.history(watch.id, OWNER)
    assert [(p.shop, int(p.price or 0), p.first_seen_at.day, p.last_seen_at.day) for p in history.points] == [
        ("a.ua", 900, 3, 3),
        ("b.ua", 1100, 1, 3),
        ("a.ua", 1000, 1, 2),
    ]
    changes = await watches.changes(OWNER, START, 0, 50)
    assert changes.total == 1
    [change] = changes.items
    assert (change.shop, change.old_price, change.price, change.target.model) == (
        "a.ua",
        Decimal(1000),
        Decimal(900),
        "TWK3A011",
    )
    assert (await watches.changes(OWNER, START + timedelta(days=3), 0, 50)).total == 0


async def test_a_failed_check_is_retried_soon_once_and_then_on_schedule(container: Container) -> None:
    market = Market()
    market.broken = True
    watches = service(container, market)
    [watch] = await watches.create(KETTLE, OWNER)
    await watches.drain()
    first = (await watches.history(watch.id, OWNER)).watch
    assert first.error == "internal error (RuntimeError); see the call journal"
    assert first.checked_at is None
    assert first.next_check_at < datetime.now(UTC) + timedelta(hours=2)
    await check_again(container, watches)
    second = (await watches.history(watch.id, OWNER)).watch
    assert second.next_check_at > datetime.now(UTC) + timedelta(hours=23)


async def test_the_same_item_is_watched_once_and_belongs_to_its_owner(container: Container) -> None:
    watches = service(container, Market())
    [first] = await watches.create(KETTLE, OWNER)
    again = WatchRequest(items=[WatchTarget(brand="bosch ", model="twk3a011")], every_hours=48)
    [second] = await watches.create(again, OWNER)
    assert (second.id, second.every_hours) == (first.id, 48)
    assert (await watches.list_all(STRANGER, 0, 50)).total == 0
    with pytest.raises(WatchNotFound):
        await watches.history(first.id, STRANGER)
    with pytest.raises(WatchNotFound):
        await watches.stop(first.id, STRANGER)
    await watches.stop(first.id, OWNER)
    assert (await watches.list_all(OWNER, 0, 50)).total == 0


async def test_a_revoked_key_stops_its_watches(container: Container) -> None:
    watches = service(container, Market())
    async with container.db.session() as session:
        session.add(ApiKey(name="gone", key_hash="abcdef012345" + "0" * 52, prefix="pds_gone"))
    await watches.create(KETTLE, "abcdef012345")
    await check_again(container, watches)
    async with container.db.session() as session:
        await session.execute(update(ApiKey).values(revoked_at=datetime.now(UTC)))
        await session.execute(update(PriceWatch).values(next_check_at=datetime.now(UTC)))
    assert await watches.drain() == 0


async def test_one_key_cannot_watch_without_limit(
    container: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(watches_module, "MAX_PER_OWNER", 1)
    watches = service(container, Market())
    await watches.create(KETTLE, OWNER)
    with pytest.raises(ValueError, match="at most 1"):
        await watches.create(WatchRequest(items=[WatchTarget(url="https://a.ua/p")]), OWNER)
    assert (await watches.list_all(OWNER, 0, 50)).total == 1


async def test_admin_sees_and_stops_every_watch(container: Container) -> None:
    async with app_client(container) as (_, client):
        created = await client.post("/admin/keys", data={"name": "Агент"}, headers=AUTH)
        found = re.search(r"pds_[A-Za-z0-9_-]{30,}", created.text)
        assert found is not None
        user = {"X-API-Key": found[0]}
        body = {"items": [{"brand": "Samsung", "model": "RB38T600FSA/UA"}]}
        started = await client.post("/v1/price_watches", json=body, headers=user)
        everyone = {"everyone": "true"}
        seen = await client.get("/v1/price_watches", params=everyone, headers=AUTH)
        assert [item["owner"] for item in seen.json()["items"]] == [started.json()[0]["owner"]]
        address = f"/v1/price_watches/{started.json()[0]['id']}"
        assert (await client.delete(address, headers=AUTH)).status_code == 204
        await client.post("/v1/price_watches", json=body, headers=AUTH)
        assert (await client.get("/v1/price_watches", params=everyone, headers=user)).json()["total"] == 0


async def test_watches_over_http_stay_private_and_reject_bad_input(container: Container) -> None:
    async with app_client(container) as (_, client):
        created = await client.post("/admin/keys", data={"name": "Інший магазин"}, headers=AUTH)
        other = re.search(r"pds_[A-Za-z0-9_-]{30,}", created.text)
        assert other is not None
        stranger = {"X-API-Key": other[0]}
        item = {"brand": "Samsung", "model": "RB38T600FSA/UA"}
        started = await client.post("/v1/price_watches", json={"items": [item]}, headers=AUTH)
        assert started.status_code == 201
        address = f"/v1/price_watches/{started.json()[0]['id']}"
        assert (await client.get(address, headers=AUTH)).status_code == 200
        assert (await client.get(address, headers=stranger)).status_code == 404
        assert (await client.delete(address, headers=stranger)).status_code == 404
        assert (await client.get("/v1/price_watches", headers=stranger)).json()["total"] == 0
        for bad in ({"items": []}, {"items": [{}]}, {"items": [item], "every_hours": 1}):
            assert (await client.post("/v1/price_watches", json=bad, headers=AUTH)).status_code == 422
        assert (await client.delete(address, headers=AUTH)).status_code == 204


async def test_a_watch_made_through_mcp_belongs_to_the_key_that_made_it(container: Container) -> None:
    async with app_client(container) as (_, client):
        created = await client.post("/admin/keys", data={"name": "Агент"}, headers=AUTH)
        key = re.search(r"pds_[A-Za-z0-9_-]{30,}", created.text)
        assert key is not None
        called = await client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "watch_prices",
                    "arguments": {"items": [{"brand": "Samsung", "model": "RB38T600FSA/UA"}]},
                },
            },
            headers={"X-API-Key": key[0], "Accept": "application/json, text/event-stream"},
        )
        assert called.status_code == 200, called.text
        mine = await client.get("/v1/price_watches", headers={"X-API-Key": key[0]})
        assert mine.json()["total"] == 1
        assert (await client.get("/v1/price_watches", headers=AUTH)).json()["total"] == 0


async def test_every_watch_tool_works_through_mcp(container: Container) -> None:
    async with connect(container) as mcp_client:
        await use_watch_tools(mcp_client)
    async with container.db.session() as session:
        assert (await session.scalars(select(PriceWatch))).all() == []


async def use_watch_tools(mcp_client: Client) -> None:
    started = await mcp_client.call_tool("watch_prices", {"items": [{"brand": "Bosch", "model": "TWK3A011"}]})
    assert not started.is_error, started
    listed = payload(await mcp_client.call_tool("list_price_watches", {}))
    assert listed["total"] == 1
    [item] = listed["items"]
    watch = {"watch_id": item["id"]}
    assert payload(await mcp_client.call_tool("price_history", watch))["watch"]["id"] == item["id"]
    assert payload(await mcp_client.call_tool("price_changes", {"days": 30}))["total"] == 0
    assert not (await mcp_client.call_tool("stop_price_watch", watch)).is_error
