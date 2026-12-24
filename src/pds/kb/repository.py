import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, literal_column, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from pds.db.models import AttributeFact, Offer, Page, Product, ResolvedAttribute, Review
from pds.db.session import Database
from pds.domain import ExtractedRecord, SourceType
from pds.extract.attributes import AttributeCatalog
from pds.identity.matcher import IdentityDecision
from pds.identity.normalizer import ModelId, compact
from pds.kb.embedding import Embedder

RRF_K = 60
MIN_DESCRIPTION_FOR_COPY_GROUP = 200


@dataclass
class StoredCounts:
    facts: int = 0
    offers: int = 0
    reviews: int = 0


@dataclass
class ProductData:
    product: Product
    attributes: list[ResolvedAttribute]
    offers: list[Offer]
    reviews: list[Review]


def description_hash(description: str | None) -> str | None:
    if not description:
        return None
    normalized = " ".join(description.lower().split())
    if len(normalized) < MIN_DESCRIPTION_FOR_COPY_GROUP:
        return None
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def text_hash(value: str) -> str:
    return hashlib.sha256(" ".join(value.lower().split()).encode("utf-8")).hexdigest()


class KnowledgeBase:
    def __init__(self, db: Database, embedder: Embedder, catalog: AttributeCatalog) -> None:
        self._db = db
        self._embedder = embedder
        self._catalog = catalog

    async def exact(self, canonical_id: str) -> Product | None:
        async with self._db.session() as session:
            result: Product | None = (
                await session.execute(select(Product).where(Product.canonical_id == canonical_id))
            ).scalar_one_or_none()
        return result

    async def hybrid_search(
        self, query: str, model_core: str | None = None, limit: int = 10
    ) -> list[Product]:
        vector = self._embedder.embed(query)
        async with self._db.session() as session:
            lexical_score = func.ts_rank(
                Product.search_tsv, func.plainto_tsquery("simple", query)
            ) + func.similarity(Product.search_text, query)
            lexical = select(Product.id).where(
                or_(
                    Product.search_tsv.op("@@")(func.plainto_tsquery("simple", query)),
                    Product.search_text.op("%")(query),
                    Product.model_core.contains(compact(query)),
                )
            )
            semantic = select(Product.id).where(Product.embedding.is_not(None))
            if model_core:
                lexical = lexical.where(Product.model_core == model_core)
                semantic = semantic.where(Product.model_core == model_core)
            lexical_ids = list(
                (await session.execute(lexical.order_by(lexical_score.desc()).limit(limit * 3))).scalars()
            )
            semantic_ids = list(
                (
                    await session.execute(
                        semantic.order_by(Product.embedding.cosine_distance(vector)).limit(limit * 3)
                    )
                ).scalars()
            )
            scores: dict[int, float] = {}
            for ranking in (lexical_ids, semantic_ids):
                for rank, product_id in enumerate(ranking, start=1):
                    scores[product_id] = scores.get(product_id, 0.0) + 1.0 / (RRF_K + rank)
            ordered = sorted(scores, key=lambda pid: scores[pid], reverse=True)[:limit]
            if not ordered:
                return []
            products = {
                p.id: p
                for p in (await session.execute(select(Product).where(Product.id.in_(ordered)))).scalars()
            }
        return [products[pid] for pid in ordered if pid in products]

    async def lookup(self, model: ModelId) -> Product | None:
        product = await self.exact(model.canonical_id)
        if product is not None:
            return product
        candidates = await self.hybrid_search(model.full, model_core=model.core, limit=5)
        if model.brand:
            candidates = [p for p in candidates if p.brand.lower() == model.brand.lower()]
        return candidates[0] if len(candidates) == 1 else None

    async def by_gtin(self, gtin: str) -> Product | None:
        async with self._db.session() as session:
            rows = await session.execute(select(Product).where(Product.gtins.contains([gtin])).limit(2))
            products = list(rows.scalars())
        return products[0] if len(products) == 1 else None

    async def get_or_create(self, model: ModelId, title: str | None = None) -> Product:
        search_text = " ".join(filter(None, [model.brand, model.full, model.raw, title]))
        values = {
            "canonical_id": model.canonical_id,
            "brand": model.brand or "unknown",
            "model_core": model.core,
            "model_suffix": model.suffix,
            "display_model": model.raw.strip() or model.full,
            "gtins": [],
            "title": title,
            "search_text": search_text,
            "embedding": self._embedder.embed(search_text),
        }
        async with self._db.session() as session:
            await session.execute(
                insert(Product).values(**values).on_conflict_do_nothing(index_elements=[Product.canonical_id])
            )
            product: Product = (
                await session.execute(select(Product).where(Product.canonical_id == model.canonical_id))
            ).scalar_one()
        return product

    async def enrich_product(
        self, product_id: int, title: str | None, gtins: set[str], category: str | None
    ) -> None:
        async with self._db.session() as session:
            product = await session.get(Product, product_id, with_for_update=True)
            if product is None:
                return
            if gtins:
                product.gtins = sorted(set(product.gtins) | gtins)
            if title and not product.title:
                product.title = title
            if category and not product.category:
                product.category = category
            product.search_text = " ".join(
                filter(None, [product.brand, product.display_model, product.title, product.category])
            )
            product.embedding = self._embedder.embed(product.search_text)

    async def upsert_page(
        self,
        url: str,
        domain: str,
        source_type: SourceType,
        title: str | None,
        fetched_at: datetime,
        http_status: int | None,
        fetch_level: int | None,
        body: str,
        description: str | None,
        decision: IdentityDecision,
        product_id: int | None,
    ) -> int:
        values: dict[str, Any] = {
            "url": url,
            "domain": domain,
            "source_type": source_type.value,
            "title": title,
            "fetched_at": fetched_at,
            "http_status": http_status,
            "fetch_level": fetch_level,
            "content_hash": hashlib.sha256(body.encode("utf-8")).hexdigest() if body else None,
            "description_hash": description_hash(description),
            "identity_verdict": decision.verdict.value,
            "identity_rule": decision.rule,
            "product_id": product_id,
        }
        async with self._db.session() as session:
            page_id: int = (
                await session.execute(
                    insert(Page)
                    .values(**values)
                    .on_conflict_do_update(
                        index_elements=[Page.url], set_={k: v for k, v in values.items() if k != "url"}
                    )
                    .returning(Page.id)
                )
            ).scalar_one()
        return page_id

    async def store_record(
        self,
        product_id: int,
        page_id: int,
        record: ExtractedRecord,
        decision: IdentityDecision,
        fetched_at: datetime,
        store_specs: bool,
    ) -> StoredCounts:
        counts = StoredCounts()
        async with self._db.session() as session:
            if store_specs:
                for spec in record.specs:
                    for normalized in self._catalog.normalize(spec.label, spec.value):
                        values = {
                            "product_id": product_id,
                            "page_id": page_id,
                            "key": normalized.key,
                            "label": normalized.label,
                            "raw_value": normalized.raw_value,
                            "value_text": normalized.value_text,
                            "value_num": normalized.value_num,
                            "unit": normalized.unit,
                            "source_url": record.url,
                            "domain": record.domain,
                            "fetched_at": fetched_at,
                            "extractor": record.extractor,
                            "raw_snippet": spec.snippet or f"{spec.label}: {spec.value}",
                            "identity_verdict": decision.verdict.value,
                        }
                        await session.execute(
                            insert(AttributeFact)
                            .values(**values)
                            .on_conflict_do_update(
                                constraint="uq_attribute_fact_source",
                                set_={
                                    k: v
                                    for k, v in values.items()
                                    if k not in ("product_id", "source_url", "key")
                                },
                            )
                        )
                        counts.facts += 1
            if decision.offers_allowed:
                for offer in sorted(
                    record.offers, key=lambda o: (o.url or record.url, o.shop or record.domain)
                ):
                    if offer.price is None and offer.availability.value == "unknown":
                        continue
                    values = {
                        "product_id": product_id,
                        "page_id": page_id,
                        "shop": offer.shop or record.domain,
                        "domain": record.domain,
                        "url": offer.url or record.url,
                        "price": offer.price,
                        "currency": offer.currency,
                        "availability": offer.availability.value,
                        "condition": offer.condition,
                        "city": offer.city,
                        "checked_at": fetched_at,
                        "extractor": record.extractor,
                        "raw_snippet": offer.snippet or "",
                        "identity_verdict": decision.verdict.value,
                    }
                    await session.execute(
                        insert(Offer)
                        .values(**values)
                        .on_conflict_do_update(
                            constraint="uq_offer_url_shop",
                            set_={k: v for k, v in values.items() if k not in ("product_id", "url", "shop")},
                            where=Offer.checked_at <= literal_column("excluded.checked_at"),
                        )
                    )
                    counts.offers += 1
            for review in sorted(record.reviews, key=lambda r: text_hash(r.text)):
                await session.execute(
                    insert(Review)
                    .values(
                        product_id=product_id,
                        page_id=page_id,
                        text=review.text,
                        text_hash=text_hash(review.text),
                        rating=review.rating,
                        best_rating=review.best_rating,
                        published_at=review.published_at,
                        source_url=record.url,
                        domain=record.domain,
                        fetched_at=fetched_at,
                        extractor=record.extractor,
                    )
                    .on_conflict_do_nothing(constraint="uq_review_text")
                )
                counts.reviews += 1
        return counts

    async def mark_refreshed(self, product_id: int, specs: bool, offers: bool, reviews: bool) -> None:
        now = datetime.now(UTC)
        values: dict[str, datetime] = {}
        if specs:
            values["specs_refreshed_at"] = now
        if offers:
            values["offers_refreshed_at"] = now
        if reviews:
            values["reviews_refreshed_at"] = now
        if not values:
            return
        async with self._db.session() as session:
            await session.execute(update(Product).where(Product.id == product_id).values(**values))

    async def load(self, product_id: int, review_limit: int = 30) -> ProductData:
        async with self._db.session() as session:
            product = await session.get(Product, product_id)
            if product is None:
                raise LookupError(f"product {product_id} not found")
            attributes = list(
                (
                    await session.execute(
                        select(ResolvedAttribute)
                        .where(ResolvedAttribute.product_id == product_id)
                        .order_by(ResolvedAttribute.key)
                    )
                ).scalars()
            )
            offers = list(
                (
                    await session.execute(
                        select(Offer).where(Offer.product_id == product_id).order_by(Offer.checked_at.desc())
                    )
                ).scalars()
            )
            reviews = list(
                (
                    await session.execute(
                        select(Review)
                        .where(Review.product_id == product_id)
                        .order_by(Review.published_at.desc().nulls_last(), Review.id.desc())
                        .limit(review_limit)
                    )
                ).scalars()
            )
        return ProductData(product, attributes, offers, reviews)
