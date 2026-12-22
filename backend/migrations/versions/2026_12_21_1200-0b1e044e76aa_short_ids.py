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

# The n-th short id (0-based) counts up to the maximum, then down from -1; past the range the cast fails.
# A counter of issued ids moves in the inserting transaction, so a rollback gives the number back.
# Plain function bodies and triggers, so it runs on PostgreSQL 12 as well.
SHORT_ID_SQL = (
    """
    CREATE OR REPLACE FUNCTION nth_short_id(n bigint, max_value bigint) RETURNS bigint LANGUAGE sql IMMUTABLE AS $$
        SELECT CASE WHEN n <= max_value THEN n ELSE max_value - n END
    $$
    """,
    """
    CREATE OR REPLACE FUNCTION assign_user_short_id() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO instance_settings (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
        UPDATE instance_settings SET issued_user_short_ids = issued_user_short_ids + 1 WHERE id = 1
        RETURNING nth_short_id(issued_user_short_ids - 1, 2147483647) INTO NEW.short_id;
        RETURN NEW;
    END $$
    """,
    """
    CREATE OR REPLACE FUNCTION assign_data_source_short_id() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        UPDATE "user" SET issued_source_short_ids = issued_source_short_ids + 1 WHERE id = NEW.user_id
        RETURNING nth_short_id(issued_source_short_ids - 1, 32767) INTO NEW.short_id;
        RETURN NEW;
    END $$
    """,
    """
    CREATE TRIGGER assign_short_id BEFORE INSERT ON "user" FOR EACH ROW EXECUTE FUNCTION assign_user_short_id()
    """,
    """
    CREATE TRIGGER assign_short_id BEFORE INSERT ON data_source
    FOR EACH ROW EXECUTE FUNCTION assign_data_source_short_id()
    """,
    # Until the old key columns go, a sample moved to another source or type keeps short ids that match
    """
    CREATE OR REPLACE FUNCTION restamp_series_sample_short_ids() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        SELECT u.short_id, d.short_id INTO NEW.user_short_id, NEW.source_short_id
        FROM data_source d JOIN "user" u ON u.id = d.user_id WHERE d.id = NEW.data_source_id;
        NEW.type_short_id := NEW.series_type_definition_id;
        RETURN NEW;
    END $$
    """,
    """
    CREATE TRIGGER restamp_short_ids BEFORE UPDATE OF data_source_id, series_type_definition_id ON series_sample
    FOR EACH ROW EXECUTE FUNCTION restamp_series_sample_short_ids()
    """,
)

_SOURCES_PER_USER_LIMIT = 65536


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    users_over, most = (
        op.get_bind()
        .execute(
            sa.text("""
                SELECT count(*), max(total) FROM (SELECT count(*) AS total FROM data_source GROUP BY user_id) per_user
                WHERE total > :limit
            """),
            {"limit": _SOURCES_PER_USER_LIMIT},
        )
        .one()
    )
    if users_over:
        raise RuntimeError(
            f"{users_over} user(s) have more than {_SOURCES_PER_USER_LIMIT} data sources (up to {most}), more than"
            " the short ids this upgrade numbers them with can hold. Merge or delete their duplicate data sources,"
            " then upgrade again."
        )
    op.add_column(
        "instance_settings",
        sa.Column("issued_user_short_ids", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("user", sa.Column("short_id", sa.Integer(), nullable=True))
    op.add_column(
        "user", sa.Column("issued_source_short_ids", sa.Integer(), server_default=sa.text("0"), nullable=False)
    )
    op.add_column("data_source", sa.Column("short_id", sa.SmallInteger(), nullable=True))
    # Catalog-only: no default, so existing rows are not rewritten. New writes fill them.
    op.add_column("series_sample", sa.Column("user_short_id", sa.Integer(), nullable=True))
    op.add_column("series_sample", sa.Column("source_short_id", sa.SmallInteger(), nullable=True))
    op.add_column("series_sample", sa.Column("type_short_id", sa.SmallInteger(), nullable=True))
    # The triggers fire on inserts and on moves to another source or type; the backfill below does neither
    for statement in SHORT_ID_SQL:
        op.execute(statement)
    op.execute("""
        UPDATE "user" u SET short_id = nth_short_id(numbered.n, 2147483647)
        FROM (SELECT id, row_number() OVER (ORDER BY created_at, id) - 1 AS n FROM "user") numbered
        WHERE u.id = numbered.id
    """)
    op.execute("""
        INSERT INTO instance_settings (id, issued_user_short_ids) SELECT 1, count(*) FROM "user"
        ON CONFLICT (id) DO UPDATE SET issued_user_short_ids = excluded.issued_user_short_ids
    """)
    op.execute("""
        UPDATE data_source d SET short_id = nth_short_id(numbered.n, 32767)
        FROM (
            SELECT id, row_number() OVER (PARTITION BY user_id ORDER BY created_at, id) - 1 AS n FROM data_source
        ) numbered
        WHERE d.id = numbered.id
    """)
    op.execute("""
        UPDATE "user" u SET issued_source_short_ids = sources.total
        FROM (SELECT user_id, count(*) AS total FROM data_source GROUP BY user_id) sources
        WHERE u.id = sources.user_id
    """)

    op.alter_column("user", "short_id", nullable=False)
    op.create_unique_constraint("uq_user_short_id", "user", ["short_id"])
    op.alter_column("data_source", "short_id", nullable=False)
    op.create_unique_constraint("uq_data_source_user_short_id", "data_source", ["user_id", "short_id"])


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP TRIGGER restamp_short_ids ON series_sample")
    op.execute("DROP FUNCTION restamp_series_sample_short_ids()")
    op.drop_column("series_sample", "type_short_id")
    op.drop_column("series_sample", "source_short_id")
    op.drop_column("series_sample", "user_short_id")
    op.execute("DROP TRIGGER assign_short_id ON data_source")
    op.execute('DROP TRIGGER assign_short_id ON "user"')
    op.execute("DROP FUNCTION assign_data_source_short_id(), assign_user_short_id(), nth_short_id(bigint, bigint)")
    op.drop_constraint("uq_data_source_user_short_id", "data_source", type_="unique")
    op.drop_column("data_source", "short_id")
    op.drop_constraint("uq_user_short_id", "user", type_="unique")
    op.drop_column("user", "issued_source_short_ids")
    op.drop_column("user", "short_id")
    op.drop_column("instance_settings", "issued_user_short_ids")
