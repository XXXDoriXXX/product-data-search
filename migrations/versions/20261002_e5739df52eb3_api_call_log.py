from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e5739df52eb3"
down_revision: str | None = "df2d9259de2d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "api_calls",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("call_id", sa.String(length=32), nullable=False),
        sa.Column("parent_call_id", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("channel", sa.String(length=10), nullable=False),
        sa.Column("method", sa.String(length=10), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("tool", sa.String(length=80), nullable=False),
        sa.Column("status", sa.Integer(), nullable=False),
        sa.Column("is_error", sa.Boolean(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("client_key", sa.String(length=16), nullable=True),
        sa.Column("client_ip", sa.String(length=64), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column("request_body", sa.Text(), nullable=False),
        sa.Column("response_body", sa.Text(), nullable=False),
        sa.Column("response_truncated", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("call_id"),
    )
    op.create_index("ix_api_calls_created", "api_calls", ["created_at"])
    op.create_index("ix_api_calls_parent", "api_calls", ["parent_call_id"])
    op.create_index("ix_api_calls_tool", "api_calls", ["tool"])


def downgrade() -> None:
    op.drop_index("ix_api_calls_tool", table_name="api_calls")
    op.drop_index("ix_api_calls_parent", table_name="api_calls")
    op.drop_index("ix_api_calls_created", table_name="api_calls")
    op.drop_table("api_calls")
