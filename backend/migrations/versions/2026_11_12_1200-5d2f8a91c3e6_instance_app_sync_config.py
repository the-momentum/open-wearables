"""instance app sync config

Revision ID: 5d2f8a91c3e6
Revises: 3c9e8b1f4d27

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "5d2f8a91c3e6"
down_revision: Union[str, None] = "3c9e8b1f4d27"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("instance_settings", sa.Column("app_health_types", postgresql.ARRAY(sa.String()), nullable=True))
    op.add_column("instance_settings", sa.Column("app_sync_days_back", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("instance_settings", "app_sync_days_back")
    op.drop_column("instance_settings", "app_health_types")
