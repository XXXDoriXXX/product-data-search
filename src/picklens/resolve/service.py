from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from picklens.config import Settings
from picklens.db.models import AttributeFact, GroundTruth, Page, ResolvedAttribute, ReviewItem, SourceTrust
from picklens.db.session import Database
from picklens.domain import Verdict
from picklens.extract.attributes import AttributeCatalog
from picklens.resolve.trust import TrustPriors
from picklens.resolve.truth import Fact, Resolution, TruthParams, resolve_attributes

IDENTITY_KEYS = frozenset({"model", "brand", "gtin"})
ACCEPTED_VERDICTS = (Verdict.SAME.value, Verdict.SAME_VARIANT.value)


class ResolutionService:
    def __init__(
        self, db: Database, priors: TrustPriors, catalog: AttributeCatalog, settings: Settings
    ) -> None:
        self._db = db
        self._priors = priors
        self._catalog = catalog
        self._params = TruthParams(
            iterations=priors.learning.truthfinder_iterations,
            prior_weight=priors.learning.truthfinder_prior_weight,
            conflict_penalty=priors.learning.conflict_penalty,
            confidence_threshold=settings.review_confidence_threshold,
            strong_trust=settings.strong_source_trust,
        )

    async def learned_priors(self, session: AsyncSession, domains: set[str]) -> dict[str, float]:
        rows = (await session.execute(select(SourceTrust).where(SourceTrust.domain.in_(domains)))).scalars()
        counts = {row.domain: (row.confirmed, row.refuted) for row in rows}
        return {d: self._priors.learned(d, *counts.get(d, (0, 0))) for d in domains}

    async def load_facts(self, session: AsyncSession, product_id: int) -> dict[str, list[Fact]]:
        rows = (
            await session.execute(
                select(AttributeFact, Page.description_hash)
                .outerjoin(Page, Page.id == AttributeFact.page_id)
                .where(
                    AttributeFact.product_id == product_id,
                    AttributeFact.identity_verdict.in_(ACCEPTED_VERDICTS),
                )
            )
        ).all()
        facts: dict[str, list[Fact]] = defaultdict(list)
        for fact, description_hash in rows:
            if fact.key in IDENTITY_KEYS or not self._priors.usable_for_specs(fact.domain):
                continue
            facts[fact.key].append(
                Fact(
                    key=fact.key,
                    label=fact.label,
                    value_text=fact.value_text or fact.raw_value,
                    value_num=fact.value_num,
                    unit=fact.unit,
                    domain=fact.domain,
                    source_url=fact.source_url,
                    fetched_at=fact.fetched_at,
                    extractor=fact.extractor,
                    raw_snippet=fact.raw_snippet,
                    copy_group=description_hash,
                )
            )
        return facts

    async def resolve_product(self, product_id: int) -> list[Resolution]:
        async with self._db.session() as session:
            facts = await self.load_facts(session, product_id)
            domains = {f.domain for items in facts.values() for f in items}
            priors = await self.learned_priors(session, domains)
            resolutions, _ = resolve_attributes(facts, priors, self._catalog, self._params)
            truths = {
                row.key: row
                for row in (
                    await session.execute(select(GroundTruth).where(GroundTruth.product_id == product_id))
                ).scalars()
            }
            resolutions = [_apply_ground_truth(r, truths.get(r.key)) for r in resolutions]
            rejected = set(
                (
                    await session.execute(
                        select(ReviewItem.subject_key).where(
                            ReviewItem.product_id == product_id,
                            ReviewItem.kind == "attribute_disputed",
                            ReviewItem.status == "rejected",
                        )
                    )
                ).scalars()
            )
            for resolution in resolutions:
                if resolution.key in rejected and resolution.key not in truths:
                    resolution.status = "rejected"
            for resolution in resolutions:
                await self._store(session, product_id, resolution)
        return resolutions

    async def _store(self, session: AsyncSession, product_id: int, resolution: Resolution) -> None:
        values = {
            "product_id": product_id,
            "key": resolution.key,
            "label": resolution.label,
            "value_text": resolution.value_text,
            "value_num": resolution.value_num,
            "unit": resolution.unit,
            "confidence": resolution.confidence,
            "status": resolution.status,
            "sources": resolution.sources,
            "alternatives": resolution.alternatives,
            "updated_at": datetime.now(UTC),
        }
        statement = insert(ResolvedAttribute).values(**values)
        await session.execute(
            statement.on_conflict_do_update(
                constraint="uq_resolved_attribute",
                set_={k: v for k, v in values.items() if k not in ("product_id", "key")},
            )
        )
        if resolution.status == "disputed":
            payload: dict[str, Any] = {
                "label": resolution.label,
                "reasons": resolution.reasons,
                "options": [
                    {
                        "value_text": resolution.value_text,
                        "value_num": resolution.value_num,
                        "unit": resolution.unit,
                        "confidence": resolution.confidence,
                        "sources": resolution.sources,
                    },
                    *resolution.alternatives,
                ],
            }
            review = insert(ReviewItem).values(
                kind="attribute_disputed",
                product_id=product_id,
                subject_key=resolution.key,
                payload=payload,
                status="open",
            )
            await session.execute(
                review.on_conflict_do_update(
                    constraint="uq_review_item",
                    set_={"payload": payload},
                    where=ReviewItem.status == "open",
                )
            )
        else:
            await session.execute(
                update(ReviewItem)
                .where(
                    ReviewItem.kind == "attribute_disputed",
                    ReviewItem.product_id == product_id,
                    ReviewItem.subject_key == resolution.key,
                    ReviewItem.status == "open",
                )
                .values(status="auto_resolved", decided_at=datetime.now(UTC))
            )


def _same_value(option: dict[str, Any], truth: GroundTruth) -> bool:
    if option.get("value_num") is not None and truth.value_num is not None:
        return bool(abs(float(option["value_num"]) - truth.value_num) < 1e-9)
    return str(option.get("value_text", "")).casefold().strip() == truth.value_text.casefold().strip()


def _apply_ground_truth(resolution: Resolution, truth: GroundTruth | None) -> Resolution:
    if truth is None:
        return resolution
    winner: dict[str, Any] = {
        "value_text": resolution.value_text,
        "value_num": resolution.value_num,
        "sources": resolution.sources,
    }
    options: list[dict[str, Any]] = [winner, *resolution.alternatives]
    matching = next((o for o in options if _same_value(o, truth)), None)
    supporting = list(matching["sources"]) if matching else []
    return Resolution(
        key=resolution.key,
        label=resolution.label,
        value_text=truth.value_text,
        value_num=truth.value_num,
        unit=truth.unit,
        confidence=1.0,
        status="resolved",
        sources=[
            {"url": None, "domain": "human_review", "fetched_at": truth.created_at.isoformat(), "trust": 1.0},
            *supporting,
        ],
        alternatives=resolution.alternatives,
        reasons=[f"ground truth from {truth.decided_by}"],
    )
