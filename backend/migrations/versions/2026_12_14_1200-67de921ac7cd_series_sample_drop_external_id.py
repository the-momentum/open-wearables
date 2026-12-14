"""series sample drop external_id

Revision ID: 67de921ac7cd
Revises: db81d1e482af

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "67de921ac7cd"
down_revision: Union[str, None] = "db81d1e482af"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The aggregate backfill step that told Garmin epochs apart by their external_id.
_EPOCH_WINDOWS = "aggregate_backfill:garmin_epoch_windows"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    bind = op.get_bind()
    has_garmin_samples = bind.execute(
        sa.text("""
            SELECT EXISTS (
                SELECT 1 FROM data_source d
                WHERE d.provider = 'garmin' AND EXISTS (SELECT 1 FROM series_sample s WHERE s.data_source_id = d.id)
            )
        """)
    ).scalar()
    done = bind.execute(
        sa.text("SELECT EXISTS (SELECT 1 FROM data_migration WHERE name = :name)"), {"name": _EPOCH_WINDOWS}
    ).scalar()
    if has_garmin_samples and not done:
        raise RuntimeError(
            "series_sample still holds Garmin epochs without their window, found by the external_id this upgrade drops."
            " Upgrade to 0.11 first and wait until its aggregate backfill has set them"
            f" (data_migration row {_EPOCH_WINDOWS}), then upgrade again."
        )
    # Catalog-only: the column's bytes stay in existing rows until they are rewritten.
    op.drop_column("series_sample", "external_id")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("series_sample", sa.Column("external_id", sa.String(length=100), nullable=True))
