from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b2e3f4a5c6d7"
down_revision: str | None = "a1d2e3f4b5c6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "map_places",
        sa.Column("country", sa.String(length=2), nullable=False),
        sa.Column("place_id", sa.String(length=48), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("lat", sa.Float(), nullable=False),
        sa.Column("lng", sa.Float(), nullable=False),
        sa.Column("tags", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.PrimaryKeyConstraint("country", "place_id"),
    )
    op.create_index("ix_map_places_position", "map_places", ["country", "lat", "lng"])
    op.create_index(
        "ix_map_places_settlements", "map_places", ["country"], postgresql_where=sa.text("tags ? 'place'")
    )


def downgrade() -> None:
    op.drop_index("ix_map_places_settlements", table_name="map_places")
    op.drop_index("ix_map_places_position", table_name="map_places")
    op.drop_table("map_places")
