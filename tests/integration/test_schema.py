import pytest
from sqlalchemy import select, text

from picklens.db.models import Product
from picklens.db.session import Database

pytestmark = pytest.mark.db


async def test_migrations_create_search_extensions(db: Database) -> None:
    async with db.session() as session:
        names = set((await session.execute(text("SELECT extname FROM pg_extension"))).scalars())
    assert {"vector", "pg_trgm"} <= names


async def test_product_search_text_feeds_tsvector(db: Database) -> None:
    async with db.session() as session:
        session.add(
            Product(
                canonical_id="samsung:RB38T600FSA",
                brand="Samsung",
                model_core="RB38T600FSA",
                display_model="RB38T600FSA/UA",
                gtins=[],
                search_text="Samsung RB38T600FSA холодильник",
            )
        )
    async with db.session() as session:
        found = (
            await session.execute(
                select(Product.canonical_id).where(
                    Product.search_tsv.op("@@")(text("plainto_tsquery('simple', 'холодильник')"))
                )
            )
        ).scalar_one()
    assert found == "samsung:RB38T600FSA"
