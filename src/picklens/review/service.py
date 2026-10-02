from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from picklens.db.models import GroundTruth, IdentityJudgment, Product, ReviewItem, SourceTrust
from picklens.db.session import Database
from picklens.domain import Verdict
from picklens.resolve.service import ResolutionService

OPEN = "open"


class ReviewError(ValueError):
    pass


class ReviewService:
    def __init__(self, db: Database, resolution: ResolutionService) -> None:
        self._db = db
        self._resolution = resolution

    async def list_items(
        self, status: str = OPEN, limit: int = 200
    ) -> list[tuple[ReviewItem, Product | None]]:
        async with self._db.session() as session:
            rows = (
                await session.execute(
                    select(ReviewItem, Product)
                    .outerjoin(Product, Product.id == ReviewItem.product_id)
                    .where(ReviewItem.status == status)
                    .order_by(ReviewItem.created_at.desc())
                    .limit(limit)
                )
            ).all()
        return [(item, product) for item, product in rows]

    async def get(self, item_id: int) -> tuple[ReviewItem, Product | None]:
        async with self._db.session() as session:
            row = (
                await session.execute(
                    select(ReviewItem, Product)
                    .outerjoin(Product, Product.id == ReviewItem.product_id)
                    .where(ReviewItem.id == item_id)
                )
            ).first()
        if row is None:
            raise ReviewError(f"review item {item_id} not found")
        return row[0], row[1]

    async def decide(self, item_id: int, choice: str, reviewer: str = "human") -> ReviewItem:
        async with self._db.session() as session:
            item = await session.get(ReviewItem, item_id, with_for_update=True)
            if item is None:
                raise ReviewError(f"review item {item_id} not found")
            if item.status != OPEN:
                raise ReviewError(f"review item {item_id} is already {item.status}")
            if item.kind == "attribute_disputed":
                await self._decide_attribute(session, item, choice, reviewer)
            elif item.kind == "identity_unsure":
                await self._decide_identity(session, item, choice, reviewer)
            else:
                raise ReviewError(f"unknown review kind {item.kind}")
            item.decided_at = datetime.now(UTC)
            product_id = item.product_id
            kind = item.kind
        if kind == "attribute_disputed" and product_id is not None:
            await self._resolution.resolve_product(product_id)
        return item

    async def _decide_attribute(
        self, session: AsyncSession, item: ReviewItem, choice: str, reviewer: str
    ) -> None:
        options: list[dict[str, Any]] = item.payload.get("options") or []
        if choice == "reject":
            item.status = "rejected"
            item.decision = {"rejected": True, "by": reviewer}
            return
        if not choice.isdigit() or int(choice) >= len(options):
            raise ReviewError(f"choice must be an option index or 'reject', got {choice!r}")
        index = int(choice)
        chosen = options[index]
        if item.product_id is None:
            raise ReviewError("attribute review item has no product")
        values = {
            "product_id": item.product_id,
            "key": item.subject_key,
            "value_text": chosen["value_text"],
            "value_num": chosen.get("value_num"),
            "unit": chosen.get("unit"),
            "decided_by": reviewer,
        }
        await session.execute(
            insert(GroundTruth)
            .values(**values)
            .on_conflict_do_update(
                constraint="uq_ground_truth",
                set_={k: v for k, v in values.items() if k not in ("product_id", "key")},
            )
        )
        confirmed = {s["domain"] for s in chosen.get("sources") or [] if s.get("domain")}
        refuted = {
            s["domain"]
            for i, option in enumerate(options)
            if i != index
            for s in option.get("sources") or []
            if s.get("domain")
        } - confirmed
        await _bump_trust(session, confirmed, refuted)
        item.status = "accepted"
        item.decision = {"option": index, "value_text": chosen["value_text"], "by": reviewer}

    async def _decide_identity(
        self, session: AsyncSession, item: ReviewItem, choice: str, reviewer: str
    ) -> None:
        verdicts = {"accept": Verdict.SAME, "reject": Verdict.DIFFERENT}
        if choice not in verdicts:
            raise ReviewError("identity review expects 'accept' or 'reject'")
        verdict = verdicts[choice]
        values = {
            "query_canonical": item.payload["query_canonical"],
            "candidate_key": item.subject_key,
            "verdict": verdict.value,
            "evidence": [*item.payload.get("evidence", []), f"decided by {reviewer}"],
            "decided_by": reviewer,
        }
        await session.execute(
            insert(IdentityJudgment)
            .values(**values)
            .on_conflict_do_update(
                constraint="uq_identity_judgment",
                set_={k: v for k, v in values.items() if k not in ("query_canonical", "candidate_key")},
            )
        )
        item.status = "accepted" if verdict == Verdict.SAME else "rejected"
        item.decision = {"verdict": verdict.value, "by": reviewer}


async def _bump_trust(session: AsyncSession, confirmed: set[str], refuted: set[str]) -> None:
    for domain, column in [*((d, "confirmed") for d in confirmed), *((d, "refuted") for d in refuted)]:
        row = {"domain": domain, "confirmed": 0, "refuted": 0}
        row[column] = 1
        statement = insert(SourceTrust).values(**row)
        await session.execute(
            statement.on_conflict_do_update(
                index_elements=[SourceTrust.domain],
                set_={column: getattr(SourceTrust, column) + 1, "updated_at": datetime.now(UTC)},
            )
        )
