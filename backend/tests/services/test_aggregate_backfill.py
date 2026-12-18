from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from pytest_mock import MockerFixture
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.integrations import redis_lock
from app.integrations.celery.tasks.aggregate_backfill_task import bound_statements, run_aggregate_backfill
from app.integrations.redis_client import get_redis_client
from app.integrations.rollup_queue import pop_dirty_days, requeue_dirty_days
from app.models import (
    DataPointSeriesArchive,
    DataSource,
    EventRecord,
    EventRecordAggregate,
    SeriesAggregate,
    WorkoutDetails,
)
from app.models.archival_setting import ArchivalSetting
from app.repositories import AggregateRepository
from app.repositories.aggregate_backfill_repository import AggregateBackfillRepository
from app.repositories.archival_repository import DataPointSeriesArchiveRepository
from app.repositories.data_migration_repository import DataMigrationRepository
from app.repositories.series_aggregate_repository import LOCAL_DAY
from app.repositories.series_rollup_repository import SeriesRollupRepository
from app.schemas.enums import (
    AggregationMethod,
    ComputedBy,
    ProviderName,
    SeriesType,
    get_series_type_id,
)
from app.schemas.utils import ArchivalSettingUpdate
from app.services.aggregate_backfill_service import aggregate_backfill_service
from app.services.archival_service import archival_service
from app.utils.exceptions import InvalidInputError
from tests.factories import (
    DataPointSeriesFactory,
    DataSourceFactory,
    EventRecordFactory,
)

AT = datetime(2025, 6, 1, 8, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _archival_settings(db: Session) -> None:
    """The row the startup seeds; the rollup steps read where retention stopped from it."""
    db.merge(ArchivalSetting(id=1, rollup_enabled=True, delete_after_days=None))
    db.flush()


@pytest.fixture
def roll_up_history(db: Session) -> None:
    """The history's rollup, off until the admin turns it on."""
    _switch_history_rollup(db, True)


def _switch_history_rollup(db: Session, on: bool) -> None:
    setting = db.get(ArchivalSetting, 1)
    assert setting is not None
    setting.history_rollup_enabled = on
    db.flush()


def _legacy_workout(db: Session, provider: ProviderName, **columns: object) -> WorkoutDetails:
    """A workout saved before the stack: its details have no aggregate rows."""
    workout = EventRecordFactory(category="workout", data_source=DataSourceFactory(provider=provider))
    detail = WorkoutDetails(record_id=workout.id, **columns)
    db.add(detail)
    db.flush()
    return detail


def _session_rows(db: Session, detail: WorkoutDetails) -> dict[int, EventRecordAggregate]:
    return {
        row.series_type_definition_id: row
        for row in db.query(EventRecordAggregate).filter(EventRecordAggregate.record_id == detail.record_id)
    }


class TestBackfillSteps:
    def test_the_history_is_rolled_up_only_once_the_admin_turns_it_on(self, db: Session) -> None:
        DataPointSeriesFactory(mapping=DataSourceFactory(), recorded_at=AT)
        ours = db.query(SeriesAggregate).filter(SeriesAggregate.computed_by == ComputedBy.OPEN_WEARABLES)

        assert aggregate_backfill_service.run(db, budget_seconds=60)
        assert ours.count() == 0

        _switch_history_rollup(db, True)
        assert not aggregate_backfill_service.is_done(db)
        assert aggregate_backfill_service.run(db, budget_seconds=60)
        assert ours.count() == 1

    def test_legacy_suunto_speed_turns_into_metres_per_second_once(self, db: Session) -> None:
        legacy = _legacy_workout(db, ProviderName.SUUNTO, average_speed=Decimal("36"), max_speed=Decimal("72"))

        assert aggregate_backfill_service.run(db, budget_seconds=60)
        aggregate_backfill_service.run(db, budget_seconds=60)

        db.refresh(legacy)
        assert (legacy.average_speed, legacy.max_speed) == (Decimal("10"), Decimal("20"))
        assert _session_rows(db, legacy)[get_series_type_id(SeriesType.speed)].avg == Decimal("10")

    def test_workout_details_become_provider_rows_and_keep_what_is_already_there(self, db: Session) -> None:
        garmin = _legacy_workout(
            db,
            ProviderName.GARMIN,
            heart_rate_min=95,
            heart_rate_avg=Decimal("148"),
            heart_rate_max=181,
            energy_burned=Decimal("512"),
        )
        oura = _legacy_workout(db, ProviderName.OURA, energy_burned=Decimal("300"))
        heart_rate = get_series_type_id(SeriesType.heart_rate)
        AggregateRepository(EventRecordAggregate).upsert(
            db,
            [
                {
                    "record_id": garmin.record_id,
                    "series_type_definition_id": heart_rate,
                    "computed_by": ComputedBy.PROVIDER,
                    "avg": Decimal("150"),
                    "count": 1,
                }
            ],
        )

        aggregate_backfill_service.run(db, budget_seconds=60)

        rows = _session_rows(db, garmin)
        assert (rows[heart_rate].min, rows[heart_rate].avg, rows[heart_rate].max) == (
            Decimal("95"),
            Decimal("150"),
            Decimal("181"),
        )
        assert rows[get_series_type_id(SeriesType.total_energy)].sum == Decimal("512")
        # Oura's workout energy has no established series yet: it stays in the column only.
        assert _session_rows(db, oura) == {}

    def test_big_sources_go_a_batch_at_a_time(self, mocker: MockerFixture, db: Session) -> None:
        """No statement covers a whole source: Suunto speeds go a batch at a time."""
        suunto = DataSourceFactory(provider=ProviderName.SUUNTO)
        workouts = [
            EventRecordFactory(category="workout", data_source=suunto, start_datetime=AT + timedelta(days=n))
            for n in range(3)
        ]
        db.add_all([WorkoutDetails(record_id=w.id, average_speed=Decimal("36")) for w in workouts])
        db.flush()
        divide = mocker.spy(AggregateBackfillRepository, "divide_suunto_speed")

        with patch("app.repositories.aggregate_backfill_repository.UPDATE_BATCH_SIZE", 1):
            assert aggregate_backfill_service.run(db, budget_seconds=60)
            aggregate_backfill_service.run(db, budget_seconds=60)

        assert [rows for rows in divide.spy_return_list if rows] == [1, 1, 1]
        assert {db.get(WorkoutDetails, w.id).average_speed for w in workouts} == {Decimal("10")}

    def test_a_source_left_halfway_goes_on_from_its_last_window(self, db: Session) -> None:
        source = DataSourceFactory(provider=ProviderName.GARMIN)
        now = datetime.now(timezone.utc)
        workouts = [
            EventRecordFactory(category="workout", data_source=source, start_datetime=now - timedelta(days=days))
            for days in (10, 2 * 365 + 10, 4 * 365 + 10)
        ]
        db.add_all([WorkoutDetails(record_id=w.id, heart_rate_avg=Decimal("140")) for w in workouts])
        db.flush()
        # A previous run mirrored this source's workouts from a year ago on, then ran out of time.
        cutoff = (now - timedelta(days=365)).date()
        get_redis_client().set("aggregate_backfill:cursor:workout_details:window", f"{source.id}|{cutoff}")
        DataMigrationRepository().mark_completed(db, "aggregate_backfill:suunto_speed")

        aggregate_backfill_service.run(db, budget_seconds=60)

        mirrored = {r.record_id for r in db.query(EventRecordAggregate)}
        assert mirrored == {workouts[1].id, workouts[2].id}

    def test_archived_days_become_our_day_rows(self, db: Session) -> None:
        source = DataSourceFactory()
        heart_rate = get_series_type_id(SeriesType.heart_rate)
        day = datetime(2024, 1, 1, tzinfo=timezone.utc)
        for method, value in ((AggregationMethod.AVG, "62"), (AggregationMethod.MAX, "140")):
            db.add(
                DataPointSeriesArchive(
                    id=uuid4(),
                    data_source_id=source.id,
                    series_type_definition_id=heart_rate,
                    bucket_start_at=day,
                    aggregation_type=method,
                    value=Decimal(value),
                    sample_count=1440,
                )
            )
        db.flush()

        aggregate_backfill_service.run(db, budget_seconds=60)

        row = db.query(SeriesAggregate).one()
        assert (row.period_start, row.computed_by, row.avg, row.max, row.count) == (
            day,
            ComputedBy.OPEN_WEARABLES,
            Decimal("62"),
            Decimal("140"),
            1440,
        )

    def test_a_run_out_of_time_goes_on_where_it_stopped(self, db: Session) -> None:
        _legacy_workout(db, ProviderName.GARMIN, heart_rate_avg=Decimal("140"))

        assert not aggregate_backfill_service.run(db, budget_seconds=0)
        assert aggregate_backfill_service.run(db, budget_seconds=60)
        assert aggregate_backfill_service.is_done(db)

    def test_a_run_that_lost_its_lock_stops(self, db: Session) -> None:
        _legacy_workout(db, ProviderName.GARMIN, heart_rate_avg=Decimal("140"))

        assert not aggregate_backfill_service.run(db, budget_seconds=60, keep_alive=lambda: False)
        assert not aggregate_backfill_service.is_done(db)

    def test_a_source_that_keeps_failing_is_skipped_and_kept_from_retention(self, db: Session) -> None:
        broken = _legacy_workout(db, ProviderName.GARMIN, heart_rate_avg=Decimal("140"))
        fine = _legacy_workout(db, ProviderName.GARMIN, heart_rate_avg=Decimal("150"))
        broken_source = db.get(DataSource, db.get(EventRecord, broken.record_id).data_source_id)
        DataPointSeriesFactory(data_source=broken_source, recorded_at=AT)
        db.add(
            DataPointSeriesArchive(
                id=uuid4(),
                data_source_id=broken_source.id,
                series_type_definition_id=get_series_type_id(SeriesType.heart_rate),
                bucket_start_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
                aggregation_type=AggregationMethod.AVG,
                value=Decimal("62"),
                sample_count=1440,
            )
        )
        db.flush()
        mirror = AggregateBackfillRepository.mirror_workout_details

        def fail_on_broken(self: AggregateBackfillRepository, db: Session, source_id: UUID, *args: object) -> None:
            if source_id == broken_source.id:
                raise OperationalError("statement", {}, Exception("canceling statement due to statement timeout"))
            mirror(self, db, source_id, *args)

        with patch.object(AggregateBackfillRepository, "mirror_workout_details", fail_on_broken):
            assert aggregate_backfill_service.run(db, budget_seconds=60)

        assert _session_rows(db, fine)
        assert not _session_rows(db, broken)
        later = datetime(2030, 1, 1, tzinfo=timezone.utc)
        retention = DataPointSeriesArchiveRepository()
        assert retention.sources_with_samples_before(db, later, UUID(int=0), 50) == []
        assert retention.delete_archive_before(db, later.date(), 50) == 0


class TestHistoryRollupSwitch:
    def test_the_status_follows_the_pass_from_off_to_done(self, db: Session) -> None:
        sources = sorted((DataSourceFactory() for _ in range(3)), key=lambda source: source.id)
        assert aggregate_backfill_service.history_rollup_status(db).state == "off"

        _switch_history_rollup(db, True)
        get_redis_client().set("aggregate_backfill:cursor:rollup_recent", str(sources[1].id))
        running = aggregate_backfill_service.history_rollup_status(db)
        assert (running.state, running.step, running.sources_done) == ("running", "rollup_recent", 2)
        assert running.sources_total == db.query(DataSource).count()

        assert aggregate_backfill_service.run(db, budget_seconds=60)
        assert aggregate_backfill_service.history_rollup_status(db).state == "done"

    def test_turned_off_again_the_backfill_counts_as_done_and_the_pass_waits(self, db: Session) -> None:
        _switch_history_rollup(db, True)
        assert not aggregate_backfill_service.is_done(db)

        _switch_history_rollup(db, False)

        assert aggregate_backfill_service.run(db, budget_seconds=60)
        assert aggregate_backfill_service.history_rollup_status(db).state == "off"

    def test_switching_it_on_queues_the_backfill(self, mocker: MockerFixture, db: Session) -> None:
        delay = mocker.patch(
            "app.integrations.celery.tasks.aggregate_backfill_task.run_aggregate_backfill.delay", autospec=True
        )
        settings = archival_service.update_settings(
            db, ArchivalSettingUpdate(rollup_enabled=True, history_rollup_enabled=True)
        )

        delay.assert_called_once()
        assert settings.history_rollup.state == "running"

    def test_switching_it_on_once_done_queues_nothing(self, mocker: MockerFixture, db: Session) -> None:
        delay = mocker.patch(
            "app.integrations.celery.tasks.aggregate_backfill_task.run_aggregate_backfill.delay", autospec=True
        )
        _switch_history_rollup(db, True)
        assert aggregate_backfill_service.run(db, budget_seconds=60)

        archival_service.update_settings(db, ArchivalSettingUpdate(rollup_enabled=True, history_rollup_enabled=True))

        delay.assert_not_called()

    def test_it_needs_the_current_rollup(self, db: Session) -> None:
        with pytest.raises(InvalidInputError) as refused:
            archival_service.update_settings(
                db, ArchivalSettingUpdate(rollup_enabled=False, history_rollup_enabled=True)
            )
        assert refused.value.status_code == 400

    def test_it_needs_the_saved_current_rollup_too(self, db: Session) -> None:
        archival_service.update_settings(db, ArchivalSettingUpdate(rollup_enabled=False))

        with pytest.raises(InvalidInputError):
            archival_service.update_settings(db, ArchivalSettingUpdate(history_rollup_enabled=True))

    def test_a_field_left_out_keeps_its_saved_value(self, mocker: MockerFixture, db: Session) -> None:
        mocker.patch(
            "app.integrations.celery.tasks.aggregate_backfill_task.run_aggregate_backfill.delay", autospec=True
        )
        archival_service.update_settings(
            db, ArchivalSettingUpdate(rollup_enabled=True, history_rollup_enabled=True, delete_after_days=90)
        )

        settings = archival_service.update_settings(db, ArchivalSettingUpdate(delete_after_days=None)).settings

        assert (settings.rollup_enabled, settings.history_rollup_enabled, settings.delete_after_days) == (
            True,
            True,
            None,
        )


class TestBackfillTask:
    def test_a_run_waits_out_one_already_in_progress(self, db: Session) -> None:
        get_redis_client().set("aggregate_backfill:lock", "1")

        assert run_aggregate_backfill() == {"skipped": "previous_run_in_progress"}

    def test_a_run_waits_for_the_data_source_merge(self, db: Session) -> None:
        """The merge moves samples between sources, behind a cursor that may have passed them."""
        _legacy_workout(db, ProviderName.GARMIN, heart_rate_avg=Decimal("140"))
        session = MagicMock(spec=Session)
        session.__enter__.return_value = db

        with patch(
            "app.integrations.celery.tasks.aggregate_backfill_task.SessionLocal", autospec=True, return_value=session
        ):
            assert run_aggregate_backfill() == {"skipped": "waiting_for_data_source_merge"}

            DataMigrationRepository().mark_completed(db, "merge_duplicate_data_sources")
            assert run_aggregate_backfill() == {"done": True}

    def test_a_lock_is_released_and_extended_only_by_its_holder(self, db: Session) -> None:
        token = redis_lock.acquire("aggregate_backfill:lock", 60)
        assert token
        assert redis_lock.acquire("aggregate_backfill:lock", 60) is None

        redis_lock.release("aggregate_backfill:lock", "someone-else")
        assert not redis_lock.extend("aggregate_backfill:lock", "someone-else", 600)
        assert get_redis_client().get("aggregate_backfill:lock") == token

        redis_lock.release("aggregate_backfill:lock", token)
        assert get_redis_client().get("aggregate_backfill:lock") is None

    def test_its_statements_are_cut_off_before_the_lock_runs_out(self, db: Session) -> None:
        bound_statements(db)
        db.commit()

        assert db.execute(text("SHOW statement_timeout")).scalar() == "5min"


@pytest.mark.usefixtures("roll_up_history")
class TestHistoryRollup:
    def _ours(self, db: Session) -> list[date]:
        rows = db.query(LOCAL_DAY).filter(SeriesAggregate.computed_by == ComputedBy.OPEN_WEARABLES)
        return sorted(day for (day,) in rows)

    def test_every_day_with_samples_gets_our_row_newest_first(self, db: Session) -> None:
        source = DataSourceFactory()
        today = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
        for days_ago in (1, 45, 400):
            DataPointSeriesFactory(mapping=source, recorded_at=today - timedelta(days=days_ago), value=Decimal("60"))

        aggregate_backfill_service.run(db, budget_seconds=60)

        assert self._ours(db) == sorted((today - timedelta(days=n)).date() for n in (1, 45, 400))

    def test_a_chunk_waits_for_a_scheduled_rollup_in_progress(self, db: Session) -> None:
        """Both write our day rows, so whichever read its samples first must not land last."""
        DataPointSeriesFactory(mapping=DataSourceFactory(), recorded_at=datetime(2025, 1, 10, 12, tzinfo=timezone.utc))
        get_redis_client().set("series_rollup:lock", "1")

        assert not aggregate_backfill_service.run(db, budget_seconds=60)
        assert self._ours(db) == []

        get_redis_client().delete("series_rollup:lock")
        assert aggregate_backfill_service.run(db, budget_seconds=60)
        assert self._ours(db) == [date(2025, 1, 10)]

    def test_a_run_rolls_up_the_days_live_writes_queued(self, db: Session) -> None:
        """Between two chunks the scheduled rollup, trying once every 15 minutes, hardly ever gets the lock."""
        source = DataSourceFactory()
        DataPointSeriesFactory(mapping=source, recorded_at=datetime(2025, 1, 10, 12, tzinfo=timezone.utc))
        requeue_dirty_days([(source.id, date(2025, 1, 10))])

        aggregate_backfill_service.run(db, budget_seconds=60)

        assert pop_dirty_days(10) == []

    def test_a_day_retention_already_emptied_keeps_its_row(self, db: Session) -> None:
        source = DataSourceFactory()
        noon = datetime(2025, 1, 10, 12, tzinfo=timezone.utc)
        samples = [
            DataPointSeriesFactory(mapping=source, recorded_at=noon + timedelta(minutes=n), value=Decimal(v))
            for n, v in ((0, "60"), (1, "80"))
        ]
        SeriesRollupRepository().roll_up(db, source.id, [date(2025, 1, 10)])
        for sample in samples:
            db.delete(sample)
        DataPointSeriesFactory(mapping=source, recorded_at=noon + timedelta(hours=1), value=Decimal("90"))
        db.get(ArchivalSetting, 1).deleted_before = date(2025, 2, 1)
        db.flush()

        aggregate_backfill_service.run(db, budget_seconds=60)

        (row,) = db.query(SeriesAggregate).filter(SeriesAggregate.computed_by == ComputedBy.OPEN_WEARABLES)
        assert row.avg == Decimal("70")

    def test_a_source_left_halfway_goes_on_from_its_last_chunk(self, db: Session) -> None:
        source = DataSourceFactory()
        for day in (date(2025, 1, 10), date(2025, 3, 10)):
            DataPointSeriesFactory(
                mapping=source, recorded_at=datetime.combine(day, datetime.min.time(), timezone.utc).replace(hour=12)
            )
        # A previous run rolled up this source from 2025-03-01 on, then ran out of time.
        get_redis_client().set("aggregate_backfill:cursor:rollup_all:day", f"{source.id}|2025-03-01")
        DataMigrationRepository().mark_completed(db, "aggregate_backfill:rollup_recent")

        aggregate_backfill_service.run(db, budget_seconds=60)

        assert self._ours(db) == [date(2025, 1, 10)]
