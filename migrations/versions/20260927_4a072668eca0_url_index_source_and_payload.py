from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "4a072668eca0"
down_revision: str | None = "262d1beb482f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "url_index", sa.Column("source", sa.String(length=20), server_default="sitemap", nullable=False)
    )
    op.add_column("url_index", sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    op.drop_column("url_index", "payload")
    op.drop_column("url_index", "source")
