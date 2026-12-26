from alembic import op

revision = "c3f4a5b6d7e8"
down_revision = "b2e3f4a5c6d7"
branch_labels = None
depends_on = None

TAGS = ("name", "name:uk", "name:en", "name:pl", "name:ru")


def upgrade() -> None:
    for number, tag in enumerate(TAGS):
        op.execute(
            f"create index ix_map_places_town_{number} on map_places (lower(tags ->> '{tag}')) "
            "where tags ? 'place'"
        )
    op.drop_index("ix_map_places_settlements", table_name="map_places")


def downgrade() -> None:
    op.create_index("ix_map_places_settlements", "map_places", ["country"], postgresql_where="tags ? 'place'")
    for number in range(len(TAGS)):
        op.drop_index(f"ix_map_places_town_{number}", table_name="map_places")
