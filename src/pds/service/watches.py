import asyncio
import random
import uuid
from collections.abc import Awaitable, Callable, Collection, Iterable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import NamedTuple

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, func, or_, select, true, update
from sqlalchemy.dialects.postgresql import distinct_on, insert

from pds.api.keys import FINGERPRINT_CHARS
from pds.db.models import ApiKey, PricePoint, PriceWatch
from pds.db.session import Database
from pds.domain import Availability, Intent
from pds.observability import get_logger
from pds.service.batches import public_error
from pds.service.pages import PageContent, PageRequest
from pds.service.schemas import ProductAnswer, ProductQuery

log = get_logger(__name__)

MAX_ITEMS = 1000
MAX_PER_OWNER = 5000
MAX_PAGE = 200
LEASE = timedelta(minutes=30)
RETRY_AFTER = timedelta(hours=1)
SPREAD = 0.1
IDLE_POLL_S = 5.0
CHECK_TIMEOUT_S = 300

Answerer = Callable[[ProductQuery, Intent | None, str], Awaitable[ProductAnswer]]
Opener = Callable[[PageRequest], Awaitable[PageContent]]


class WatchNotFound(Exception):
    pass


class WatchTarget(BaseModel):
    brand: str | None = Field(default=None, max_length=80)
    model: str | None = Field(default=None, max_length=160, description="Watch this model in every shop")
    url: str | None = Field(default=None, max_length=2000, description="Watch this one product page")

    @model_validator(mode="after")
    def model_or_url(self) -> "WatchTarget":
        if bool(self.model) == bool(self.url):
            raise ValueError("give either model (with brand) or url")
        return self

    @property
    def key(self) -> str:
        return self.url or f"{(self.brand or '').strip().lower()}|{(self.model or '').strip().upper()}"


class WatchRequest(BaseModel):
    items: list[WatchTarget] = Field(min_length=1, max_length=MAX_ITEMS)
    every_hours: int = Field(default=24, ge=6, le=168)


class Watch(BaseModel):
    id: uuid.UUID
    owner: str = Field(description="Fingerprint of the API key that asked for it")
    target: WatchTarget
    every_hours: int
    next_check_at: datetime
    checked_at: datetime | None
    error: str | None


class WatchList(BaseModel):
    total: int
    items: list[Watch]


class PriceSeen(BaseModel):
    shop: str
    domain: str
    condition: str
    url: str
    price: Decimal | None
    currency: str
    availability: str
    first_seen_at: datetime = Field(description="When this price and availability were first seen")
    last_seen_at: datetime = Field(description="When they were last confirmed")


class PriceHistory(BaseModel):
    watch: Watch
    points: list[PriceSeen] = Field(description="Newest first; a new point appears only on a change")


class PriceChange(BaseModel):
    watch_id: uuid.UUID
    target: WatchTarget
    shop: str
    domain: str
    condition: str
    url: str
    currency: str
    old_price: Decimal | None
    price: Decimal | None
    old_availability: str
    availability: str
    changed_at: datetime


class PriceChanges(BaseModel):
    total: int
    items: list[PriceChange]


class SeenOffer(NamedTuple):
    shop: str
    domain: str
    condition: str
    url: str
    price: Decimal | None
    currency: str
    availability: str
    seen_at: datetime


def best_per_shop(offers: Iterable[SeenOffer]) -> list[SeenOffer]:
    def order(offer: SeenOffer) -> tuple[bool, bool, Decimal, str]:
        return (
            offer.price is None,
            offer.availability == Availability.OUT_OF_STOCK,
            offer.price or Decimal(0),
            offer.url,
        )

    best: dict[tuple[str, str, str], SeenOffer] = {}
    for offer in sorted(offers, key=order):
        best.setdefault((offer.domain, offer.shop, offer.condition), offer)
    return list(best.values())


def _watch(row: PriceWatch) -> Watch:
    return Watch(
        id=row.id,
        owner=row.owner,
        target=WatchTarget.model_validate(row.target),
        every_hours=row.every_hours,
        next_check_at=row.next_check_at,
        checked_at=row.checked_at,
        error=row.error,
    )


class WatchService:
    def __init__(
        self,
        db: Database,
        answer: Answerer,
        open_page: Opener,
        concurrency: int,
        admins: Collection[str],
    ) -> None:
        self._db = db
        self._answer = answer
        self._open = open_page
        self._concurrency = concurrency
        self._permanent_owners = ["", *admins]

    async def create(self, request: WatchRequest, owner: str) -> list[Watch]:
        now = datetime.now(UTC)
        targets = {target.key: target for target in request.items}
        statement = insert(PriceWatch).values(
            [
                {
                    "id": uuid.uuid4(),
                    "owner": owner,
                    "target_key": key,
                    "target": target.model_dump(),
                    "every_hours": request.every_hours,
                    "next_check_at": now,
                }
                for key, target in targets.items()
            ]
        )
        statement = statement.on_conflict_do_update(
            constraint="uq_price_watch_target", set_={"every_hours": statement.excluded.every_hours}
        )
        async with self._db.session() as session:
            watches = [_watch(row) for row in await session.scalars(statement.returning(PriceWatch))]
            total = await session.scalar(
                select(func.count()).select_from(PriceWatch).where(PriceWatch.owner == owner)
            )
            if (total or 0) > MAX_PER_OWNER:
                raise ValueError(f"one key can watch at most {MAX_PER_OWNER} targets")
            return watches

    async def list_all(self, owner: str | None, offset: int, limit: int) -> WatchList:
        mine = true() if owner is None else PriceWatch.owner == owner
        async with self._db.session() as session:
            total = await session.scalar(select(func.count()).select_from(PriceWatch).where(mine))
            rows = await session.scalars(
                select(PriceWatch)
                .where(mine)
                .order_by(PriceWatch.created_at, PriceWatch.id)
                .offset(offset)
                .limit(max(1, min(limit, MAX_PAGE)))
            )
            return WatchList(total=total or 0, items=[_watch(row) for row in rows])

    async def history(self, watch_id: uuid.UUID, owner: str) -> PriceHistory:
        async with self._db.session() as session:
            row = await session.get(PriceWatch, watch_id)
            if row is None or row.owner != owner:
                raise WatchNotFound(str(watch_id))
            points = await session.scalars(
                select(PricePoint)
                .where(PricePoint.watch_id == watch_id)
                .order_by(PricePoint.first_seen_at.desc(), PricePoint.id.desc())
            )
            return PriceHistory(
                watch=_watch(row),
                points=[PriceSeen.model_validate(p, from_attributes=True) for p in points],
            )

    async def stop(self, watch_id: uuid.UUID, owner: str | None) -> None:
        mine = true() if owner is None else PriceWatch.owner == owner
        async with self._db.session() as session:
            gone = await session.scalar(
                delete(PriceWatch).where(PriceWatch.id == watch_id, mine).returning(PriceWatch.id)
            )
        if gone is None:
            raise WatchNotFound(str(watch_id))

    async def changes(self, owner: str, since: datetime, offset: int, limit: int) -> PriceChanges:
        shop = (PricePoint.watch_id, PricePoint.domain, PricePoint.shop, PricePoint.condition)
        order = (PricePoint.first_seen_at, PricePoint.id)
        steps = (
            select(
                PricePoint,
                PriceWatch.target,
                func.lag(PricePoint.price).over(partition_by=shop, order_by=order).label("old_price"),
                func.lag(PricePoint.availability)
                .over(partition_by=shop, order_by=order)
                .label("old_availability"),
            )
            .join(PriceWatch, PriceWatch.id == PricePoint.watch_id)
            .where(PriceWatch.owner == owner)
            .subquery()
        )
        changed = (steps.c.first_seen_at >= since, steps.c.old_availability.is_not(None))
        async with self._db.session() as session:
            total = await session.scalar(select(func.count()).select_from(steps).where(*changed))
            rows = await session.execute(
                select(steps, steps.c.first_seen_at.label("changed_at"))
                .where(*changed)
                .order_by(steps.c.first_seen_at.desc(), steps.c.id.desc())
                .offset(offset)
                .limit(max(1, min(limit, MAX_PAGE)))
            )
            items = [PriceChange.model_validate(dict(row)) for row in rows.mappings()]
        return PriceChanges(total=total or 0, items=items)

    async def claim(self) -> Watch | None:
        now = datetime.now(UTC)
        active_keys = select(func.left(ApiKey.key_hash, FINGERPRINT_CHARS)).where(ApiKey.revoked_at.is_(None))
        due = (
            select(PriceWatch.id)
            .where(
                PriceWatch.next_check_at <= now,
                or_(PriceWatch.owner.in_(self._permanent_owners), PriceWatch.owner.in_(active_keys)),
            )
            .order_by(PriceWatch.next_check_at)
            .limit(1)
            .with_for_update(skip_locked=True)
            .scalar_subquery()
        )
        async with self._db.session() as session:
            row = await session.scalar(
                update(PriceWatch)
                .where(PriceWatch.id == due)
                .values(next_check_at=now + LEASE)
                .returning(PriceWatch)
            )
            return _watch(row) if row is not None else None

    async def _look(self, target: WatchTarget) -> list[SeenOffer]:
        if target.url is not None:
            page = await self._open(PageRequest(url=target.url))
            if not page.ok:
                raise ValueError(page.error or f"status {page.status}")
            return [
                SeenOffer(
                    offer.shop or page.domain,
                    page.domain,
                    offer.condition,
                    target.url,
                    offer.price,
                    offer.currency,
                    offer.availability,
                    page.fetched_at,
                )
                for offer in page.offers
            ]
        query = ProductQuery(brand=target.brand, model=target.model)
        answer = await self._answer(query, Intent.OFFERS, "price_watch")
        return [
            SeenOffer(
                offer.shop,
                offer.domain,
                offer.condition,
                offer.url,
                offer.price,
                offer.currency,
                offer.availability,
                offer.checked_at,
            )
            for offer in answer.offers
        ]

    async def _record(self, watch: Watch, offers: list[SeenOffer]) -> None:
        async with self._db.session() as session:
            if await session.get(PriceWatch, watch.id, with_for_update=True) is None:
                return
            latest = await session.scalars(
                select(PricePoint)
                .where(PricePoint.watch_id == watch.id)
                .ext(distinct_on(PricePoint.domain, PricePoint.shop, PricePoint.condition))
                .order_by(
                    PricePoint.domain,
                    PricePoint.shop,
                    PricePoint.condition,
                    PricePoint.first_seen_at.desc(),
                    PricePoint.id.desc(),
                )
            )
            known = {(p.domain, p.shop, p.condition): p for p in latest}
            for offer in best_per_shop(offers):
                last = known.get((offer.domain, offer.shop, offer.condition))
                if last is not None and offer.seen_at <= last.last_seen_at:
                    continue
                if (
                    last is not None
                    and last.price == offer.price
                    and last.currency == offer.currency
                    and last.availability == offer.availability
                ):
                    last.last_seen_at = offer.seen_at
                    last.url = offer.url
                    continue
                session.add(
                    PricePoint(
                        watch_id=watch.id,
                        shop=offer.shop,
                        domain=offer.domain,
                        condition=offer.condition,
                        url=offer.url,
                        price=offer.price,
                        currency=offer.currency,
                        availability=offer.availability,
                        first_seen_at=offer.seen_at,
                        last_seen_at=offer.seen_at,
                    )
                )

    async def check(self, watch: Watch) -> None:
        error: str | None = None
        try:
            offers = await asyncio.wait_for(self._look(watch.target), CHECK_TIMEOUT_S)
            await self._record(watch, offers)
            if not offers:
                error = "no offers found"
        except Exception as exc:
            log.warning("price_watch_failed", watch=str(watch.id), error=f"{type(exc).__name__}: {exc}")
            error = public_error(exc)
        now = datetime.now(UTC)
        every = timedelta(hours=watch.every_hours)
        wait = RETRY_AFTER if error and not watch.error else every * random.uniform(1, 1 + SPREAD)
        async with self._db.session() as session:
            await session.execute(
                update(PriceWatch)
                .where(PriceWatch.id == watch.id)
                .values(
                    next_check_at=now + wait,
                    error=error,
                    checked_at=PriceWatch.checked_at if error else now,
                )
            )

    async def drain(self) -> int:
        checked = 0
        while (watch := await self.claim()) is not None:
            await self.check(watch)
            checked += 1
        return checked

    async def _keep_checking(self) -> None:
        while True:
            try:
                checked = await self.drain()
            except Exception as exc:
                log.warning("price_watch_runner_failed", error=f"{type(exc).__name__}: {exc}")
                checked = 0
            if not checked:
                await asyncio.sleep(IDLE_POLL_S)

    async def run_forever(self) -> None:
        await asyncio.gather(*(self._keep_checking() for _ in range(self._concurrency)))
