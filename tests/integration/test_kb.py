import pytest

from pds.db.session import Database
from pds.extract.attributes import get_attribute_catalog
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
