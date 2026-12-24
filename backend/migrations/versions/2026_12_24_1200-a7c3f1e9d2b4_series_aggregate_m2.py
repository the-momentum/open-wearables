"""series aggregate m2 for standard deviation

Revision ID: a7c3f1e9d2b4
Revises: bc7919069555

Adds series_aggregate.m2: Welford's sum of squared deviations from the mean over the period's samples,
stored alongside the existing sum/avg/min/max/count so the sample standard deviation is available without
a re-read of every sample (sqrt(m2 / (count - 1)); periods merge their days by Chan's parallel formula).
Nullable and backfilled by the rollup as it recomputes; existing rows read as null (std dev unavailable)
until then.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a7c3f1e9d2b4"
down_revision: Union[str, None] = "bc7919069555"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("series_aggregate", sa.Column("m2", sa.Numeric(), nullable=True))


def downgrade() -> None:
    op.drop_column("series_aggregate", "m2")
