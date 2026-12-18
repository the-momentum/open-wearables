"""series sample drop id

Revision ID: bad2e0ed50a3
Revises: 3f6b9c2d8e41

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "bad2e0ed50a3"
down_revision: Union[str, None] = "3f6b9c2d8e41"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Catalog-only: the column's bytes stay in existing rows until they are rewritten; its index goes at once.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column("series_sample", "id")


def downgrade() -> None:
    # Rewrites the table to fill the new column.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column(
        "series_sample",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
    )
    op.alter_column("series_sample", "id", server_default=None)
    op.create_primary_key("series_sample_pkey", "series_sample", ["id"])
