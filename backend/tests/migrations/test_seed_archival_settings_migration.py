from collections.abc import Callable

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.utils.migrations import load_migration

migration = load_migration("2026_12_22_1200-7f3a9c2d4e81_seed_archival_settings.py")

Step = Callable[[Callable[[], None]], None]


@pytest.fixture
def run(db: Session) -> Step:
    def _run(step: Callable[[], None]) -> None:
        with Operations.context(MigrationContext.configure(connection=db.connection())):
            step()
        db.expire_all()

    return _run


class TestSeedArchivalSettingsMigration:
    def test_creates_the_default_singleton_row(self, db: Session, run: Step) -> None:
        db.execute(text("DELETE FROM archival_settings"))

        run(migration.upgrade)

        row = db.execute(
            text(
                "SELECT id, rollup_enabled, history_rollup_enabled, delete_after_days, deleted_before "
                "FROM archival_settings"
            )
        ).one()
        assert tuple(row) == (1, True, False, None, None)

    def test_keeps_an_existing_row_untouched(self, db: Session, run: Step) -> None:
        db.execute(text("DELETE FROM archival_settings"))
        db.execute(
            text(
                "INSERT INTO archival_settings (id, rollup_enabled, history_rollup_enabled, delete_after_days) "
                "VALUES (1, false, true, 30)"
            )
        )

        run(migration.upgrade)

        row = db.execute(
            text("SELECT rollup_enabled, history_rollup_enabled, delete_after_days FROM archival_settings WHERE id = 1")
        ).one()
        assert tuple(row) == (False, True, 30)

    def test_downgrade_keeps_the_row(self, db: Session, run: Step) -> None:
        run(migration.upgrade)

        run(migration.downgrade)

        assert db.execute(text("SELECT count(*) FROM archival_settings WHERE id = 1")).scalar_one() == 1
