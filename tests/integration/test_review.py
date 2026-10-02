from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from picklens.config import Settings
from picklens.db.models import (
    AttributeFact,
    GroundTruth,
    IdentityJudgment,
    Product,
    ResolvedAttribute,
    ReviewItem,
    SourceTrust,
)
from picklens.db.session import Database
from picklens.extract.attributes import get_attribute_catalog
from picklens.resolve.service import ResolutionService
from picklens.resolve.trust import get_trust_priors
from picklens.review.routes import build_review_router
from picklens.review.service import ReviewError, ReviewService

pytestmark = pytest.mark.db
NOW = datetime(2026, 9, 27, 12, tzinfo=UTC)


async def seed(db: Database, values: dict[str, float]) -> int:
    async with db.session() as session:
        product = Product(
            canonical_id="samsung:RB38T600FSA",
            brand="Samsung",
            model_core="RB38T600FSA",
            display_model="RB38T600FSA/UA",
            gtins=[],
            search_text="Samsung RB38T600FSA",
        )
        session.add(product)
        await session.flush()
        for domain, value in values.items():
            session.add(
                AttributeFact(
                    product_id=product.id,
                    key="volume_total",
                    label="Загальний об'єм",
                    raw_value=f"{value:g} л",
                    value_text=f"{value:g}",
                    value_num=value,
                    unit="l",
                    source_url=f"https://{domain}/p",
                    domain=domain,
                    fetched_at=NOW,
                    extractor="test",
                    raw_snippet=f"Загальний об'єм: {value:g} л",
                    identity_verdict="same",
                )
            )
        session.add(
            AttributeFact(
                product_id=product.id,
                key="volume_total",
                label="Загальний об'єм",
                raw_value="999 л",
                value_text="999",
                value_num=999,
                unit="l",
                source_url="https://neighbour.ua/p",
                domain="neighbour.ua",
                fetched_at=NOW,
                extractor="test",
                raw_snippet="999",
                identity_verdict="different",
            )
        )
        return product.id


def services(db: Database) -> tuple[ResolutionService, ReviewService]:
    resolution = ResolutionService(db, get_trust_priors(), get_attribute_catalog(), Settings())
    return resolution, ReviewService(db, resolution)


async def test_resolution_stores_values_and_ignores_rejected_identity(db: Database) -> None:
    product_id = await seed(db, {"samsung.com": 385, "rozetka.com.ua": 385})
    resolution, _ = services(db)
    results = await resolution.resolve_product(product_id)
    assert [(r.key, r.value_text, r.status) for r in results] == [("volume_total", "385", "resolved")]
    async with db.session() as session:
        stored = (await session.execute(select(ResolvedAttribute))).scalar_one()
        items = (await session.execute(select(ReviewItem))).scalars().all()
    assert {s["domain"] for s in stored.sources} == {"samsung.com", "rozetka.com.ua"}
    assert items == []


async def test_disputed_value_is_queued_and_human_decision_becomes_ground_truth(db: Database) -> None:
    product_id = await seed(db, {"rozetka.com.ua": 390, "comfy.ua": 385})
    resolution, review = services(db)
    results = await resolution.resolve_product(product_id)
    assert results[0].status == "disputed"
    items = await review.list_items()
    assert len(items) == 1
    item, product = items[0]
    assert product is not None
    options = item.payload["options"]
    comfy_index = next(i for i, o in enumerate(options) if o["value_text"] == "385")

    await review.decide(item.id, str(comfy_index))

    async with db.session() as session:
        truth = (await session.execute(select(GroundTruth))).scalar_one()
        trust = {
            t.domain: (t.confirmed, t.refuted) for t in (await session.execute(select(SourceTrust))).scalars()
        }
        resolved = (await session.execute(select(ResolvedAttribute))).scalar_one()
    assert truth.value_text == "385"
    assert trust == {"comfy.ua": (1, 0), "rozetka.com.ua": (0, 1)}
    assert (resolved.value_text, resolved.confidence, resolved.status) == ("385", 1.0, "resolved")
    assert resolved.sources[0]["domain"] == "human_review"
    assert [s["domain"] for s in resolved.sources[1:]] == ["comfy.ua"]
    with pytest.raises(ReviewError, match="already"):
        await review.decide(item.id, "0")


async def test_rejected_attribute_is_hidden(db: Database) -> None:
    product_id = await seed(db, {"rozetka.com.ua": 390, "comfy.ua": 385})
    resolution, review = services(db)
    await resolution.resolve_product(product_id)
    item, _ = (await review.list_items())[0]
    await review.decide(item.id, "reject")
    async with db.session() as session:
        resolved = (await session.execute(select(ResolvedAttribute))).scalar_one()
    assert resolved.status == "rejected"


async def test_identity_review_records_human_verdict(db: Database) -> None:
    async with db.session() as session:
        item = ReviewItem(
            kind="identity_unsure",
            product_id=None,
            subject_key="https://shop.ua/p/rb38t600fsa-zz9",
            payload={
                "query_canonical": "samsung:RB38T600FSA",
                "query_model": "RB38T600FSA/UA",
                "candidate": {"title": "Samsung RB38T600FSA/ZZ9"},
                "evidence": ["unknown suffix ZZ9"],
            },
        )
        session.add(item)
        await session.flush()
        item_id = item.id
    _, review = services(db)
    app = FastAPI()
    app.include_router(build_review_router(review))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        page = await client.get("/review")
    assert 'href="https://shop.ua/p/rb38t600fsa-zz9"' in page.text
    with pytest.raises(ReviewError):
        await review.decide(item_id, "3")
    await review.decide(item_id, "reject")
    async with db.session() as session:
        judgment = (await session.execute(select(IdentityJudgment))).scalar_one()
    assert (judgment.verdict, judgment.decided_by) == ("different", "human")


async def test_non_http_subject_is_never_rendered_as_link(db: Database) -> None:
    async with db.session() as session:
        session.add(
            ReviewItem(
                kind="identity_unsure",
                product_id=None,
                subject_key="javascript:alert(document.cookie)",
                payload={"query_canonical": "samsung:X", "query_model": "X", "candidate": {}, "evidence": []},
            )
        )
    _, review = services(db)
    app = FastAPI()
    app.include_router(build_review_router(review))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        page = await client.get("/review")
    assert 'href="javascript:' not in page.text
    assert "<code>javascript:alert(document.cookie)</code>" in page.text


async def test_review_ui_lists_and_decides_with_htmx(db: Database) -> None:
    product_id = await seed(db, {"rozetka.com.ua": 390, "comfy.ua": 385})
    resolution, review = services(db)
    await resolution.resolve_product(product_id)
    app = FastAPI()
    app.include_router(build_review_router(review))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        page = await client.get("/review")
        assert page.status_code == 200
        assert "Загальний об" in page.text
        assert 'hx-post="/review/' in page.text
        assert "script-src https://cdn.jsdelivr.net" in page.headers["content-security-policy"]
        item, _ = (await review.list_items())[0]
        decided = await client.post(f"/review/{item.id}/decide", data={"choice": "0"})
        assert decided.status_code == 200
        assert "Рішення: accepted" in decided.text
        again = await client.post(f"/review/{item.id}/decide", data={"choice": "0"})
        assert "already accepted" in again.text
