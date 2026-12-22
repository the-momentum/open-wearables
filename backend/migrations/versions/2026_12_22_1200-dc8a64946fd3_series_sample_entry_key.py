"""series_sample entry key

Revision ID: dc8a64946fd3
Revises: 7045b6620672
Create Date: 2026-12-22 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "dc8a64946fd3"
down_revision: Union[str, None] = "7045b6620672"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_OLD = "uq_series_sample_source_type_time"
_NEW = "uq_series_sample_source_type_time_entry"
_OLD_COLUMNS = ["data_source_id", "series_type_definition_id", "recorded_at"]


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    # Catalog-only: stored rows read the default without a rewrite
    op.add_column("series_sample", sa.Column("entry_key", sa.String(100), nullable=False, server_default=""))
    # Stored rows all have an empty entry key, so they stay unique per source, type and instant
    op.create_unique_constraint(_NEW, "series_sample", [*_OLD_COLUMNS, "entry_key"])
    op.drop_constraint(_OLD, "series_sample", type_="unique")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    # Items that share an instant can't fit the old key, so only one stays: the one without a key, or the lowest key
    op.execute("""
        DELETE FROM series_sample s
        USING series_sample kept
        WHERE s.entry_key <> ''
            AND kept.data_source_id = s.data_source_id
            AND kept.series_type_definition_id = s.series_type_definition_id
            AND kept.recorded_at = s.recorded_at
            AND kept.entry_key < s.entry_key
    """)
    op.create_unique_constraint(_OLD, "series_sample", _OLD_COLUMNS)
    op.drop_constraint(_NEW, "series_sample", type_="unique")
    op.drop_column("series_sample", "entry_key")
