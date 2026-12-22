"""series sample drop created_at

Revision ID: db81d1e482af
Revises: 020b44b2a5a2

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "db81d1e482af"
down_revision: Union[str, None] = "020b44b2a5a2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Catalog-only: the column's bytes stay in existing rows until they are rewritten.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column("series_sample", "created_at")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column(
        "series_sample",
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
