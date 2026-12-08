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
_SKIPPED_SOURCE = "aggregate_backfill:skipped:"
_BACKUP_COLUMNS = (
    "external_id, data_source_id, recorded_at, zone_offset, window_seconds, value, series_type_definition_id,"
    " is_daily_total, created_at"
)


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
    # The backfill left the day values of a source it skipped behind; without the flag they would read as readings.
    skipped = (
        bind.execute(
            sa.text("SELECT substr(name, :start)::uuid FROM data_migration WHERE starts_with(name, :prefix)"),
            {"start": len(_SKIPPED_SOURCE) + 1, "prefix": _SKIPPED_SOURCE},
        )
        .scalars()
        .all()
    )
    if skipped:
        bind.execute(
            sa.text(f"""
                WITH moved AS (
                    DELETE FROM series_sample s
                    WHERE s.data_source_id = ANY(:sources) AND s.is_daily_total IS TRUE
                    RETURNING {", ".join(f"s.{column.strip()}" for column in _BACKUP_COLUMNS.split(","))}
                )
                INSERT INTO series_sample_backup (id, {_BACKUP_COLUMNS})
                SELECT gen_random_uuid(), {_BACKUP_COLUMNS} FROM moved
            """),
            {"sources": list(skipped)},
        )
    # Catalog-only: the column's bytes stay in existing rows until they are rewritten.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column("series_sample", "is_daily_total")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("series_sample", sa.Column("is_daily_total", sa.Boolean(), nullable=True))
