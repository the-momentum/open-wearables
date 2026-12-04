"""series sample drop is_daily_total

Revision ID: 020b44b2a5a2
Revises: bad2e0ed50a3

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "020b44b2a5a2"
down_revision: Union[str, None] = "bad2e0ed50a3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The aggregate backfill steps that move the flagged day values out of series_sample.
_MOVES_DAY_VALUES = ("aggregate_backfill:history_recent", "aggregate_backfill:history_all")


def upgrade() -> None:
    bind = op.get_bind()
    has_samples = bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM series_sample)")).scalar()
    done = bind.execute(
        sa.text("SELECT count(*) FROM data_migration WHERE name = ANY(:names)"), {"names": list(_MOVES_DAY_VALUES)}
    ).scalar()
    if has_samples and done < len(_MOVES_DAY_VALUES):
        raise RuntimeError(
            "series_sample still holds day values marked by is_daily_total, which this upgrade drops. Upgrade to 0.11"
            " first and wait until its aggregate backfill has moved them (data_migration rows"
            f" {' and '.join(_MOVES_DAY_VALUES)}), then upgrade again."
        )
    # Catalog-only: the column's bytes stay in existing rows until they are rewritten.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column("series_sample", "is_daily_total")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("series_sample", sa.Column("is_daily_total", sa.Boolean(), nullable=True))
