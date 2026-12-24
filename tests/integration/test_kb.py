import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from pds.db.session import Database
from pds.domain import Availability, ExtractedRecord, OfferData, ReviewData, SourceType, Verdict
from pds.extract.attributes import get_attribute_catalog
from pds.identity.matcher import IdentityDecision
from pds.identity.normalizer import normalize_model
from pds.kb.embedding import HashingEmbedder
from pds.kb.repository import KnowledgeBase

pytestmark = pytest.mark.db


def kb(db: Database) -> KnowledgeBase:
    return KnowledgeBase(db, HashingEmbedder(), get_attribute_catalog())


async def test_hybrid_search_applies_model_core_filter_inside_retrieval(db: Database) -> None:
    base = kb(db)
    for raw in ("RB38T600FSA/UA", "RB38T603FSA/UA", "RB38T600FWW/UA"):
        await base.get_or_create(normalize_model(raw, "Samsung"), title=f"Холодильник Samsung {raw}")
    unfiltered = await base.hybrid_search("Samsung RB38T600FSA холодильник")
    assert len(unfiltered) == 3
    filtered = await base.hybrid_search("Samsung RB38T600FSA холодильник", model_core="RB38T600FSA")
    assert [p.model_core for p in filtered] == ["RB38T600FSA"]


async def test_lookup_finds_product_without_brand_by_exact_core(db: Database) -> None:
    base = kb(db)
    await base.get_or_create(normalize_model("EW6SN406WI", "Electrolux"), title="Пральна машина Electrolux")
    found = await base.lookup(normalize_model("ew6sn406wi"))
    assert found is not None
    assert found.brand == "Electrolux"
    assert await base.lookup(normalize_model("EW6SN426WI")) is None


def test_hashing_embedder_is_normalized_and_deterministic() -> None:
    embedder = HashingEmbedder()
    first = embedder.embed("Samsung RB38T600FSA")
    assert first == embedder.embed("samsung rb38t600fsa")
    assert abs(sum(v * v for v in first) - 1.0) < 1e-9
    near = sum(a * b for a, b in zip(first, embedder.embed("Samsung RB38T603FSA"), strict=True))
    far = sum(a * b for a, b in zip(first, embedder.embed("Bosch SMS4HVI33E"), strict=True))
    assert near > far


async def test_aggregator_offers_are_kept_per_shop_and_freshest_wins(db: Database) -> None:
    base = kb(db)
    product = await base.get_or_create(normalize_model("RB38C676ES9/UA", "Samsung"))
    decision = IdentityDecision(Verdict.SAME, "mpn_match", [], offers_allowed=True)
    url = "https://hotline.ua/ua/bt-holodilniki/samsung-rb38c676es9/"

    def record(price: int) -> ExtractedRecord:
        return ExtractedRecord(
            url=url,
            domain="hotline.ua",
            extractor="adapter:hotline:json",
            offers=[
                OfferData(price=Decimal(price + i), shop=shop, availability=Availability.IN_STOCK, url=url)
                for i, shop in enumerate(["Comfy", "Allo", "Foxtrot"])
            ],
        )

    now = datetime.now(UTC)
    page_id = await base.upsert_page(
        url, "hotline.ua", SourceType.AGGREGATOR, None, now, 200, 1, "x", None, decision, product.id
    )
    await base.store_record(product.id, page_id, record(30000), decision, now, store_specs=True)
    await base.store_record(
        product.id, page_id, record(29000), decision, now - timedelta(hours=2), store_specs=True
    )
    await base.store_record(
        product.id, page_id, record(28000), decision, now + timedelta(minutes=5), store_specs=True
    )
    offers = (await base.load(product.id)).offers
    assert sorted((o.shop, int(o.price or 0)) for o in offers) == [
        ("Allo", 28001),
        ("Comfy", 28000),
        ("Foxtrot", 28002),
    ]


async def test_two_requests_can_store_the_same_offers_and_reviews_at_once(db: Database) -> None:
    base = kb(db)
    product = await base.get_or_create(normalize_model("KGG 52 MM 13", "Greta"))
    decision = IdentityDecision(Verdict.SAME, "mpn_match", [], offers_allowed=True)
    url = "https://comfy.ua/ua/plita-gazovaja-greta-kgg-52-mm-13-g.html"
    now = datetime.now(UTC)
    page_id = await base.upsert_page(
        url, "comfy.ua", SourceType.TOP_RETAILER, None, now, 200, 1, "x", None, decision, product.id
    )
    record = ExtractedRecord(
        url=url,
        domain="comfy.ua",
        extractor="adapter:comfy:json",
        offers=[OfferData(price=Decimal(100 + i), shop=f"Shop {i}", url=url) for i in range(100)],
        reviews=[ReviewData(text=f"Гарна плита, відгук {i}") for i in range(100)],
    )
    opposite = record.model_copy(update={"offers": record.offers[::-1], "reviews": record.reviews[::-1]})
    await asyncio.gather(
        *(
            base.store_record(product.id, page_id, r, decision, now, store_specs=True)
            for r in (record, opposite)
        )
    )
    stored = await base.load(product.id, review_limit=200)
    assert (len(stored.offers), len(stored.reviews)) == (100, 100)
