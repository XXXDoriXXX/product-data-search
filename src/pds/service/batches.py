import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update

from pds.db.models import Batch, BatchItem
from pds.db.session import Database
from pds.domain import Intent
from pds.observability import get_logger
from pds.service.schemas import ProductAnswer, ProductQuery

log = get_logger(__name__)

MAX_ITEMS = 1000
MAX_ATTEMPTS = 2
DEFAULT_CONCURRENCY = 6
IDLE_POLL_S = 1.0
MAX_ERROR_CHARS = 1000
MAX_PAGE = 100
RETENTION = timedelta(days=7)
CLEANUP_EVERY_S = 60
DELETED_PER_CLEANUP = 20

Operation = Literal["find_offers", "search_product", "get_specs", "get_reviews"]
Answerer = Callable[[ProductQuery, Intent | None, str], Awaitable[ProductAnswer]]


class BatchForbidden(Exception):
    pass


class BatchNotFound(Exception):
    pass


class BatchRequest(BaseModel):
    operation: Operation = "find_offers"
    items: list[ProductQuery] = Field(min_length=1, max_length=MAX_ITEMS)


class BatchStatus(BaseModel):
    id: uuid.UUID
    operation: str
    total: int
    pending: int
    running: int
    done: int
    failed: int
    created_at: datetime
    finished_at: datetime | None


class BatchResultItem(BaseModel):
    position: int
    status: str
    request: ProductQuery
    answer: ProductAnswer | None = None
    error: str | None = None
    finished_at: datetime | None = None


class BatchResults(BaseModel):
    id: uuid.UUID
    items: list[BatchResultItem]
    next_offset: int | None


def public_error(exc: Exception) -> str:
    if isinstance(exc, TimeoutError):
        return "timed out"
    if isinstance(exc, ValueError):
        return f"invalid request: {exc}"[:MAX_ERROR_CHARS]
    return f"internal error ({type(exc).__name__}); see the call journal"


def intent_for(operation: str, query: ProductQuery) -> Intent | None:
    if operation == "find_offers":
        return Intent.USED if query.intent == Intent.USED else Intent.OFFERS
    if operation == "get_specs":
        return Intent.SPECS
    if operation == "get_reviews":
        return Intent.REVIEWS
    return None


class BatchService:
    def __init__(self, db: Database, answer: Answerer, concurrency: int = DEFAULT_CONCURRENCY) -> None:
        self._db = db
        self._answer = answer
        self._slots = asyncio.Semaphore(concurrency)
        self._concurrency = concurrency
        self._tasks: set[asyncio.Task[None]] = set()

    async def create(self, request: BatchRequest, client_key: str | None) -> BatchStatus:
        batch_id = uuid.uuid4()
        async with self._db.session() as session:
            session.add(
                Batch(
                    id=batch_id, operation=request.operation, client_key=client_key, total=len(request.items)
                )
            )
            await session.flush()
            session.add_all(
                BatchItem(
                    batch_id=batch_id,
                    position=n,
                    request=item.model_dump(mode="json"),
                    status="pending",
                    attempts=0,
                )
                for n, item in enumerate(request.items)
            )
        return await self._status(batch_id)

    async def _batch(self, batch_id: uuid.UUID, client_key: str | None, admin: bool) -> Batch:
        async with self._db.session() as session:
            batch = await session.get(Batch, batch_id)
        if batch is None:
            raise BatchNotFound(str(batch_id))
        if not admin and batch.client_key != client_key:
            raise BatchForbidden(str(batch_id))
        return batch

    async def _status(self, batch_id: uuid.UUID) -> BatchStatus:
        async with self._db.session() as session:
            batch = await session.get(Batch, batch_id)
            if batch is None:
                raise BatchNotFound(str(batch_id))
            rows = await session.execute(
                select(BatchItem.status, func.count())
                .where(BatchItem.batch_id == batch_id)
                .group_by(BatchItem.status)
            )
            counts = {str(status): int(count) for status, count in rows.all()}
        return BatchStatus(
            id=batch.id,
            operation=batch.operation,
            total=batch.total,
            pending=counts.get("pending", 0),
            running=counts.get("running", 0),
            done=counts.get("done", 0),
            failed=counts.get("failed", 0),
            created_at=batch.created_at,
            finished_at=batch.finished_at,
        )

    async def status(self, batch_id: uuid.UUID, client_key: str | None, admin: bool) -> BatchStatus:
        await self._batch(batch_id, client_key, admin)
        return await self._status(batch_id)

    async def results(
        self, batch_id: uuid.UUID, client_key: str | None, admin: bool, offset: int, limit: int
    ) -> BatchResults:
        await self._batch(batch_id, client_key, admin)
        size = max(1, min(limit, MAX_PAGE))
        async with self._db.session() as session:
            rows = list(
                (
                    await session.execute(
                        select(BatchItem)
                        .where(BatchItem.batch_id == batch_id, BatchItem.position >= offset)
                        .order_by(BatchItem.position)
                        .limit(size + 1)
                    )
                ).scalars()
            )
        items = [
            BatchResultItem(
                position=row.position,
                status=row.status,
                request=ProductQuery.model_validate(row.request),
                answer=ProductAnswer.model_validate(row.result) if row.result is not None else None,
                error=row.error,
                finished_at=row.finished_at,
            )
            for row in rows[:size]
        ]
        return BatchResults(
            id=batch_id, items=items, next_offset=rows[size].position if len(rows) > size else None
        )

    async def recover(self) -> int:
        async with self._db.session() as session:
            result = await session.execute(
                update(BatchItem)
                .where(BatchItem.status == "running")
                .values(status="pending", started_at=None)
            )
        return int(getattr(result, "rowcount", 0) or 0)

    async def claim(self, limit: int) -> list[BatchItem]:
        async with self._db.session() as session:
            picked = (
                select(BatchItem.id)
                .where(BatchItem.status == "pending")
                .order_by(BatchItem.id)
                .limit(limit)
                .with_for_update(skip_locked=True)
                .scalar_subquery()
            )
            rows = await session.execute(
                update(BatchItem)
                .where(BatchItem.id.in_(picked))
                .values(status="running", attempts=BatchItem.attempts + 1, started_at=datetime.now(UTC))
                .returning(BatchItem)
            )
            return list(rows.scalars())

    async def _finish(self, item: BatchItem, result: ProductAnswer | None, error: str | None) -> None:
        retry = error is not None and item.attempts < MAX_ATTEMPTS
        async with self._db.session() as session:
            await session.execute(
                update(BatchItem)
                .where(BatchItem.id == item.id)
                .values(
                    status="pending" if retry else ("failed" if error else "done"),
                    result=result.model_dump(mode="json") if result is not None else None,
                    error=error,
                    finished_at=None if retry else datetime.now(UTC),
                )
            )
            await session.flush()
            await session.execute(select(Batch.id).where(Batch.id == item.batch_id).with_for_update())
            left = await session.scalar(
                select(func.count())
                .select_from(BatchItem)
                .where(BatchItem.batch_id == item.batch_id, BatchItem.status.in_(("pending", "running")))
            )
            if not left:
                await session.execute(
                    update(Batch)
                    .where(Batch.id == item.batch_id, Batch.finished_at.is_(None))
                    .values(finished_at=datetime.now(UTC))
                )

    async def _run(self, item: BatchItem, operation: str) -> None:
        try:
            query = ProductQuery.model_validate(item.request)
            answer = await self._answer(query, intent_for(operation, query), f"batch_{operation}")
        except Exception as exc:
            log.warning("batch_item_failed", item=item.id, error=f"{type(exc).__name__}: {exc}")
            await self._finish(item, None, public_error(exc))
        else:
            await self._finish(item, answer, None)
        finally:
            self._slots.release()

    async def _operation(self, batch_id: uuid.UUID) -> str:
        async with self._db.session() as session:
            batch = await session.get(Batch, batch_id)
        return batch.operation if batch is not None else "find_offers"

    async def step(self) -> int:
        free = 0
        while free < self._concurrency and not self._slots.locked():
            await self._slots.acquire()
            free += 1
        claimed = await self.claim(free) if free else []
        for _ in range(free - len(claimed)):
            self._slots.release()
        for item in claimed:
            task = asyncio.ensure_future(self._run(item, await self._operation(item.batch_id)))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return len(claimed)

    async def drain(self) -> None:
        while await self.step() or self._tasks:
            if self._tasks:
                await asyncio.wait(self._tasks, return_when=asyncio.FIRST_COMPLETED)

    async def delete_expired(self) -> int:
        unfinished = select(BatchItem.id).where(
            BatchItem.batch_id == Batch.id, BatchItem.status.in_(("pending", "running"))
        )
        expired = (
            select(Batch.id)
            .where(Batch.created_at < datetime.now(UTC) - RETENTION, ~unfinished.exists())
            .order_by(Batch.created_at)
            .limit(DELETED_PER_CLEANUP)
            .scalar_subquery()
        )
        async with self._db.session() as session:
            result = await session.execute(delete(Batch).where(Batch.id.in_(expired)))
        return int(getattr(result, "rowcount", 0) or 0)

    async def run_forever(self) -> None:
        await self.recover()
        next_cleanup = time.monotonic()
        while True:
            try:
                if time.monotonic() >= next_cleanup:
                    next_cleanup = time.monotonic() + CLEANUP_EVERY_S
                    await self.delete_expired()
                started = await self.step()
            except Exception as exc:
                log.warning("batch_runner_failed", error=f"{type(exc).__name__}: {exc}")
                started = 0
            if not started:
                await asyncio.sleep(IDLE_POLL_S)
