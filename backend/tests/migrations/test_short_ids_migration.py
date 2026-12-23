from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.integrations.celery.tasks import rewrite_series_short_ids_task as rewrite_task
from app.repositories.data_migration_repository import DataMigrationRepository
from tests.utils.migrations import load_migration

migration = load_migration("2026_12_21_1200-0b1e044e76aa_short_ids.py")
fill_migration = load_migration("2026_12_23_1200-bc7919069555_series_sample_fill_short_ids.py")

Step = Callable[[Callable[[], None]], None]
_START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def downgrade() -> None:
    fill_migration.downgrade()
    migration.downgrade()


def upgrade() -> None:
    migration.upgrade()
    fill_migration.upgrade()


@pytest.fixture
def run(db: Session) -> Step:
    def _run(step: Callable[[], None]) -> None:
        with Operations.context(MigrationContext.configure(connection=db.connection())):
            step()
        db.expire_all()

    return _run


def old_user(db: Session, created_minutes: int) -> UUID:
    user_id = uuid4()
    db.execute(
        text('INSERT INTO "user" (id, created_at) VALUES (:id, :at)'),
        {"id": user_id, "at": _START + timedelta(minutes=created_minutes)},
    )
    return user_id


def old_source(db: Session, user_id: UUID, created_minutes: int) -> UUID:
    source_id = uuid4()
    db.execute(
        text(
            "INSERT INTO data_source (id, user_id, provider, device_model, created_at)"
            " VALUES (:id, :user, 'apple', :id, :at)"
        ),
        {"id": source_id, "user": user_id, "at": _START + timedelta(minutes=created_minutes)},
    )
    return source_id


def short_id(db: Session, table: str, row_id: UUID) -> int:
    return db.execute(text(f'SELECT short_id FROM "{table}" WHERE id = :id'), {"id": row_id}).scalar_one()


class TestShortIdsMigration:
    def test_existing_rows_are_numbered_in_creation_order_and_new_rows_continue(self, db: Session, run: Step) -> None:
        run(downgrade)
        later, earlier = old_user(db, 2), old_user(db, 1)
        second, first = old_source(db, later, 4), old_source(db, later, 3)
        users = db.execute(text('SELECT count(*) FROM "user"')).scalar_one()

        run(upgrade)

        assert short_id(db, "user", later) == short_id(db, "user", earlier) + 1
        numbers = db.execute(text('SELECT short_id FROM "user" ORDER BY short_id')).scalars().all()
        assert numbers == list(range(users))
        assert (short_id(db, "data_source", first), short_id(db, "data_source", second)) == (0, 1)
        assert short_id(db, "user", old_user(db, 5)) == users
        assert short_id(db, "data_source", old_source(db, later, 5)) == 2

    def test_a_user_without_sources_starts_its_sources_at_zero(self, db: Session, run: Step) -> None:
        run(downgrade)
        user_id = old_user(db, 1)

        run(upgrade)

        assert short_id(db, "data_source", old_source(db, user_id, 2)) == 0

    def test_a_user_with_more_sources_than_short_ids_stops_the_upgrade(self, db: Session, run: Step) -> None:
        run(downgrade)
        user_id = old_user(db, 1)
        db.execute(
            text("""
                INSERT INTO data_source (id, user_id, provider, device_model)
                SELECT gen_random_uuid(), :user, 'apple', n::text FROM generate_series(1, 65537) n
            """),
            {"user": user_id},
        )

        with pytest.raises(RuntimeError, match="1 user\\(s\\) have more than 65536 data sources \\(up to 65537\\)"):
            run(upgrade)

    @pytest.mark.parametrize(("n", "expected"), [(0, 0), (32767, 32767), (32768, -1), (32769, -2), (65535, -32768)])
    def test_the_nth_short_id_continues_below_zero_past_the_maximum(self, db: Session, n: int, expected: int) -> None:
        assert db.execute(text("SELECT nth_short_id(:n, 32767)"), {"n": n}).scalar_one() == expected


def rewrite_recorded(db: Session) -> None:
    for name in (rewrite_task.MIGRATION, rewrite_task.STARTED):
        DataMigrationRepository().mark_completed(db, name)


def rewrite_markers(db: Session) -> list[str]:
    return list(db.execute(text("SELECT name FROM data_migration WHERE name LIKE 'series_short_ids%'")).scalars())


class TestFillShortIdsMigration:
    def test_a_downgrade_lets_the_rewrite_run_again(self, db: Session, run: Step) -> None:
        rewrite_recorded(db)

        run(fill_migration.downgrade)

        assert rewrite_markers(db) == []
        run(fill_migration.upgrade)

    def test_an_upgrade_runs_the_rewrite_again(self, db: Session, run: Step) -> None:
        run(fill_migration.downgrade)
        rewrite_recorded(db)

        run(fill_migration.upgrade)

        assert rewrite_markers(db) == []
