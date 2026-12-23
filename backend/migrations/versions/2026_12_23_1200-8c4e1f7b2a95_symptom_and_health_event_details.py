"""symptom and health event details

Revision ID: 8c4e1f7b2a95
Revises: 0b1e044e76aa

Symptoms and health events from the mobile SDKs are event records keyed by their external id,
like reproductive health entries: several symptoms logged for one day share their interval.
The two partial unique indexes on event_record are rebuilt to take in both categories.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8c4e1f7b2a95"
down_revision: Union[str, None] = "0b1e044e76aa"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_OLD_CATEGORIES = "('meal', 'reproductive_health')"
_NEW_CATEGORIES = "('meal', 'reproductive_health', 'symptom', 'health_event')"
_ADDED_CATEGORIES = "('symptom', 'health_event')"
_TIME = "ix_event_record_source_time"
_EXTERNAL_ID = "ix_event_record_source_external_id"

# Each step below may already be done: the tables commit before the concurrent index builds,
# so a retry after a failed build starts over with whatever the first attempt left behind.


def _drop_index(name: str) -> None:
    op.drop_index(name, table_name="event_record", postgresql_concurrently=True, if_exists=True)


def _replace_index(name: str, columns: list[str], where: str) -> None:
    """Build the new index under a temporary name first, so uniqueness is enforced throughout."""
    tmp = f"{name}_tmp"
    # A failed concurrent build leaves an invalid index behind, which IF NOT EXISTS would keep.
    invalid = op.get_bind().execute(
        sa.text(
            "SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :name AND NOT i.indisvalid"
        ),
        {"name": tmp},
    )
    if invalid.first():
        _drop_index(tmp)
    op.create_index(
        tmp,
        "event_record",
        columns,
        unique=True,
        postgresql_where=sa.text(where),
        postgresql_concurrently=True,
        if_not_exists=True,
    )
    _drop_index(name)
    op.execute(f"ALTER INDEX {tmp} RENAME TO {name}")


def _key_by_external_id(categories: str) -> None:
    with op.get_context().autocommit_block():
        _replace_index(_EXTERNAL_ID, ["data_source_id", "external_id"], f"category IN {categories}")
        _replace_index(_TIME, ["data_source_id", "start_datetime", "end_datetime"], f"category NOT IN {categories}")


def upgrade() -> None:
    op.create_table(
        "symptom_details",
        sa.Column("value", sa.String(length=32), nullable=True),
        sa.Column("record_id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["record_id"], ["event_record.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("record_id"),
        if_not_exists=True,
    )
    op.create_table(
        "health_event_details",
        sa.Column("value", sa.String(length=32), nullable=True),
        sa.Column("threshold", sa.Numeric(precision=10, scale=3), nullable=True),
        sa.Column("threshold_unit", sa.String(length=32), nullable=True),
        sa.Column("audio_level_db", sa.Numeric(precision=10, scale=3), nullable=True),
        sa.Column("record_id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["record_id"], ["event_record.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("record_id"),
        if_not_exists=True,
    )
    _key_by_external_id(_NEW_CATEGORIES)


def downgrade() -> None:
    # The older time index would reject entries that share an interval, so they go first.
    op.execute(f"DELETE FROM event_record WHERE category IN {_ADDED_CATEGORIES}")
    op.execute(f"DELETE FROM data_type_coverage WHERE data_type IN {_ADDED_CATEGORIES}")
    op.drop_table("health_event_details", if_exists=True)
    op.drop_table("symptom_details", if_exists=True)
    _key_by_external_id(_OLD_CATEGORIES)
