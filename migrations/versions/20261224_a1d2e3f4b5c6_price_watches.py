from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a1d2e3f4b5c6"
down_revision: str | None = "9c3d4e5f6a71"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "price_watches",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner", sa.String(length=16), nullable=False),
        sa.Column("target_key", sa.Text(), nullable=False),
        sa.Column("target", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("every_hours", sa.Integer(), nullable=False),
        sa.Column("next_check_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner", "target_key", name="uq_price_watch_target"),
    )
    op.create_index("ix_price_watches_next_check", "price_watches", ["next_check_at"])
    op.create_table(
        "price_points",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("watch_id", sa.UUID(), nullable=False),
        sa.Column("shop", sa.String(length=200), nullable=False),
        sa.Column("domain", sa.String(length=120), nullable=False),
        sa.Column("condition", sa.String(length=10), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("price", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("availability", sa.String(length=20), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["watch_id"], ["price_watches.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_price_points_watch", "price_points", ["watch_id", "first_seen_at"])


def downgrade() -> None:
    op.drop_index("ix_price_points_watch", table_name="price_points")
    op.drop_table("price_points")
    op.drop_index("ix_price_watches_next_check", table_name="price_watches")
    op.drop_table("price_watches")
