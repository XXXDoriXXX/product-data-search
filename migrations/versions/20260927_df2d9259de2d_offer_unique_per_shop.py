from collections.abc import Sequence

from alembic import op

revision: str = "df2d9259de2d"
down_revision: str | None = "4a072668eca0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(op.f("uq_offer_url"), "offers", type_="unique")
    op.create_unique_constraint("uq_offer_url_shop", "offers", ["product_id", "url", "shop"])


def downgrade() -> None:
    op.drop_constraint("uq_offer_url_shop", "offers", type_="unique")
    op.create_unique_constraint(
        op.f("uq_offer_url"), "offers", ["product_id", "url"], postgresql_nulls_not_distinct=False
    )
