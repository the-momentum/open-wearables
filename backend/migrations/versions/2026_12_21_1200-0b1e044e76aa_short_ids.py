"""short ids for users, data sources and series samples

Revision ID: 0b1e044e76aa
Revises: 7045b6620672

Users and data sources get short numbers that series_sample will key on instead of the source UUID.
Existing rows are numbered in creation order here; the triggers number every later insert.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0b1e044e76aa"
down_revision: Union[str, None] = "7045b6620672"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_USER_MAX = 2**31 - 1
_SOURCE_MAX = 2**15 - 1

# Frozen copy of app/models/short_ids.py as of this revision.
_TRIGGER_SQL = (
    """
CREATE OR REPLACE FUNCTION next_short_id(assigned bigint, max_value bigint) RETURNS bigint
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN assigned = max_value THEN -1 WHEN assigned < 0 THEN assigned - 1 ELSE assigned + 1 END
$$
""",
    f"""
CREATE OR REPLACE FUNCTION assign_user_short_id() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    assigned bigint;
BEGIN
    IF NEW.short_id IS NULL THEN
        INSERT INTO instance_settings (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
        SELECT next_user_short_id INTO assigned FROM instance_settings WHERE id = 1 FOR NO KEY UPDATE;
        IF assigned < -{_USER_MAX} - 1 THEN
            RAISE EXCEPTION 'user short ids are exhausted';
        END IF;
        UPDATE instance_settings SET next_user_short_id = next_short_id(assigned, {_USER_MAX}) WHERE id = 1;
        NEW.short_id := assigned;
    END IF;
    RETURN NEW;
END
$$
""",
    f"""
CREATE OR REPLACE FUNCTION assign_data_source_short_id() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    assigned bigint;
BEGIN
    IF NEW.short_id IS NULL THEN
        SELECT next_source_short_id INTO assigned FROM "user" WHERE id = NEW.user_id FOR NO KEY UPDATE;
        IF assigned < -{_SOURCE_MAX} - 1 THEN
            RAISE EXCEPTION USING MESSAGE = 'data source short ids are exhausted for user ' || NEW.user_id;
        END IF;
        UPDATE "user" SET next_source_short_id = next_short_id(assigned, {_SOURCE_MAX}) WHERE id = NEW.user_id;
        NEW.short_id := assigned;
    END IF;
    RETURN NEW;
END
$$
""",
    """
CREATE OR REPLACE TRIGGER assign_short_id BEFORE INSERT ON "user"
FOR EACH ROW EXECUTE FUNCTION assign_user_short_id()
""",
    """
CREATE OR REPLACE TRIGGER assign_short_id BEFORE INSERT ON data_source
FOR EACH ROW EXECUTE FUNCTION assign_data_source_short_id()
""",
)


def _nth(position: str, max_value: int) -> str:
    """The short id handed out at a 0-based position: up to the maximum, then down from -1."""
    return f"CASE WHEN {position} <= {max_value} THEN {position} ELSE {max_value} - {position} END"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column(
        "instance_settings",
        sa.Column("next_user_short_id", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("user", sa.Column("short_id", sa.Integer(), nullable=True))
    op.add_column("user", sa.Column("next_source_short_id", sa.Integer(), server_default=sa.text("0"), nullable=False))
    op.add_column("data_source", sa.Column("short_id", sa.SmallInteger(), nullable=True))

    op.execute(f"""
        UPDATE "user" u SET short_id = {_nth("numbered.position", _USER_MAX)}
        FROM (SELECT id, row_number() OVER (ORDER BY created_at, id) - 1 AS position FROM "user") numbered
        WHERE u.id = numbered.id
    """)
    op.execute(f"""
        INSERT INTO instance_settings (id, next_user_short_id)
        SELECT 1, {_nth("count(*)", _USER_MAX)} FROM "user"
        ON CONFLICT (id) DO UPDATE SET next_user_short_id = excluded.next_user_short_id
    """)
    op.execute(f"""
        UPDATE data_source d SET short_id = {_nth("numbered.position", _SOURCE_MAX)}
        FROM (
            SELECT id, row_number() OVER (PARTITION BY user_id ORDER BY created_at, id) - 1 AS position
            FROM data_source
        ) numbered
        WHERE d.id = numbered.id
    """)
    op.execute(f"""
        UPDATE "user" u SET next_source_short_id = {_nth("sources.total", _SOURCE_MAX)}
        FROM (SELECT user_id, count(*) AS total FROM data_source GROUP BY user_id) sources
        WHERE u.id = sources.user_id
    """)

    op.alter_column("user", "short_id", nullable=False)
    op.create_unique_constraint("uq_user_short_id", "user", ["short_id"])
    op.alter_column("data_source", "short_id", nullable=False)
    op.create_unique_constraint("uq_data_source_user_short_id", "data_source", ["user_id", "short_id"])
    for statement in _TRIGGER_SQL:
        op.execute(statement)

    # Catalog-only: no default, so existing rows are not rewritten. New writes fill them.
    op.add_column("series_sample", sa.Column("user_short_id", sa.Integer(), nullable=True))
    op.add_column("series_sample", sa.Column("source_short_id", sa.SmallInteger(), nullable=True))
    op.add_column("series_sample", sa.Column("type_short_id", sa.SmallInteger(), nullable=True))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column("series_sample", "type_short_id")
    op.drop_column("series_sample", "source_short_id")
    op.drop_column("series_sample", "user_short_id")
    op.execute("DROP TRIGGER IF EXISTS assign_short_id ON data_source")
    op.execute('DROP TRIGGER IF EXISTS assign_short_id ON "user"')
    op.execute("DROP FUNCTION IF EXISTS assign_data_source_short_id()")
    op.execute("DROP FUNCTION IF EXISTS assign_user_short_id()")
    op.execute("DROP FUNCTION IF EXISTS next_short_id(bigint, bigint)")
    op.drop_constraint("uq_data_source_user_short_id", "data_source", type_="unique")
    op.drop_column("data_source", "short_id")
    op.drop_constraint("uq_user_short_id", "user", type_="unique")
    op.drop_column("user", "next_source_short_id")
    op.drop_column("user", "short_id")
    op.drop_column("instance_settings", "next_user_short_id")
