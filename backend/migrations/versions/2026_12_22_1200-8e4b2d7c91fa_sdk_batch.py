"""sdk_batch

Revision ID: 8e4b2d7c91fa
Revises: 0b1e044e76aa

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "8e4b2d7c91fa"
down_revision: Union[str, None] = "0b1e044e76aa"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # The foreign key locks "user" against writes, so don't queue every writer behind a long transaction
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "sdk_batch",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("payload_ref", sa.Text(), nullable=True),
        sa.Column("sync_session_id", sa.Text(), nullable=True),
        sa.Column("sync_type", sa.String(length=32), nullable=True),
        sa.Column("requeues", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("connection_revoked", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("written", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_sdk_batch_status_updated_at", "sdk_batch", ["status", "updated_at"], unique=False)
    op.create_index("ix_sdk_batch_user_created_at", "sdk_batch", ["user_id", "created_at"], unique=False)


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_index("ix_sdk_batch_user_created_at", table_name="sdk_batch")
    op.drop_index("ix_sdk_batch_status_updated_at", table_name="sdk_batch")
    op.drop_table("sdk_batch")
