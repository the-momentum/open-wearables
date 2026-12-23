"""Tests for the one-off merge of split data sources and duplicate events."""

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.integrations.rollup_queue import pop_dirty_days
from app.models import (
    DataSource,
    EventRecord,
    EventRecordAggregate,
    HealthScore,
    SeriesAggregate,
    SeriesSample,
    WorkoutDetails,
)
from app.repositories import AggregateRepository
from app.repositories.data_type_coverage_repository import data_type_coverage_repository
from app.schemas.data_type_coverage import CoverageSpan
from app.schemas.enums import ComputedBy, PeriodKind, ProviderName, SeriesType, get_series_type_id
from app.schemas.model_crud.activities import CalendarPeriod
from app.schemas.sync_status import DataTypeKind
from tests.factories import (
    DataPointSeriesFactory,
    DataSourceFactory,
    EventRecordFactory,
    HealthEventDetailsFactory,
    HealthScoreFactory,
    MealDetailsFactory,
    ReproductiveHealthDetailsFactory,
    SeriesTypeDefinitionFactory,
    SleepDetailsFactory,
    SymptomDetailsFactory,
    UserFactory,
    WorkoutDetailsFactory,
)

_SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "data_migrations" / "merge_duplicate_data_sources.py"
START = datetime(2026, 9, 1, 7, tzinfo=timezone.utc)
DETAIL_FACTORIES = {
    "meal": MealDetailsFactory,
    "reproductive_health": ReproductiveHealthDetailsFactory,
    "symptom": SymptomDetailsFactory,
    "health_event": HealthEventDetailsFactory,
    "workout": WorkoutDetailsFactory,
    "sleep": SleepDetailsFactory,
}


def _load_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("merge_duplicate_data_sources", _SCRIPT_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


merge_module = _load_module()
merge_duplicate_data_sources = merge_module.merge_duplicate_data_sources


def _event(ds: DataSource, start: datetime = START, category: str = "workout", **kwargs: str) -> EventRecord:
    return EventRecordFactory(
        data_source=ds, category=category, start_datetime=start, end_datetime=start + timedelta(hours=1), **kwargs
    )


def _split_source() -> tuple[DataSource, DataSource]:
    """A source phase 1 merges away, and the existing one it merges into."""
    user = UserFactory()
    unknown = DataSourceFactory(user=user, provider=ProviderName.GARMIN, device_model="unknown", source="garmin")
    return unknown, DataSourceFactory(user=user, provider=ProviderName.GARMIN, device_model=None, source="garmin")


def _cover(db: Session, ds: DataSource, *events: EventRecord) -> None:
    """Record the events' coverage as ingest does, and commit so that a rollback keeps both."""
    data_type_coverage_repository.record(
        db,
        [
            CoverageSpan(ds.user_id, ds.provider, e.category, DataTypeKind.EVENT, e.start_datetime, e.end_datetime)
            for e in events
        ],
    )
    db.commit()


def _coverage(db: Session, ds: DataSource) -> dict[str, tuple[datetime, datetime]]:
    rows = data_type_coverage_repository.list_for_user(db, ds.user_id, provider=ds.provider)
    return {row.data_type: (row.coverage_start, row.coverage_end) for row in rows}


class TestMergeDuplicateDataSources:
    def test_placeholder_model_merges_into_existing_source(self, db: Session) -> None:
        user = UserFactory()
        unknown = DataSourceFactory(user=user, provider=ProviderName.GARMIN, device_model="unknown", source="garmin")
        target = DataSourceFactory(user=user, provider=ProviderName.GARMIN, device_model=None, source="garmin")
        _event(unknown)
        _event(target)
        moved = _event(unknown, START + timedelta(days=1))
        DataPointSeriesFactory(data_source=unknown, recorded_at=START)
        unknown_id = unknown.id

        result = merge_duplicate_data_sources(db, dry_run=False)
        db.expire_all()

        assert result["merged_sources"] == 1
        assert db.query(DataSource).filter(DataSource.id == unknown_id).one_or_none() is None
        assert db.query(EventRecord).filter(EventRecord.data_source_id == target.id).count() == 2
        assert db.get(EventRecord, moved.id).data_source_id == target.id

    def test_platform_model_without_target_is_renamed(self, db: Session) -> None:
        ds = DataSourceFactory(
            provider=ProviderName.GOOGLE_HEALTH, device_model="HEALTH_KIT", source="google_health_api"
        )

        merge_duplicate_data_sources(db, dry_run=False)
        db.expire_all()

        assert db.get(DataSource, ds.id).device_model is None

    def test_duplicate_event_keeps_specific_source_and_its_score(self, db: Session) -> None:
        user = UserFactory()
        legacy = DataSourceFactory(user=user, provider=ProviderName.APPLE, device_model="Watch6,2", source="apple")
        writer = DataSourceFactory(
            user=user, provider=ProviderName.APPLE, device_model="Watch6,2", source="Apple Watch"
        )
        dropped = _event(legacy, category="sleep")
        kept = _event(writer, category="sleep")
        score = HealthScoreFactory(data_source=legacy, provider=ProviderName.APPLE, event_record_id=dropped.id)
        dropped_id = dropped.id

        result = merge_duplicate_data_sources(db, dry_run=False)
        db.expire_all()

        assert result["duplicate_events_removed"] == 1
        assert db.query(EventRecord).filter(EventRecord.id == dropped_id).one_or_none() is None
        assert db.get(HealthScore, score.id).event_record_id == kept.id

    @pytest.mark.parametrize("category", ["meal", "reproductive_health", "symptom", "health_event"])
    def test_entries_keyed_by_external_id_may_share_an_interval(self, db: Session, category: str) -> None:
        user = UserFactory()
        ds = DataSourceFactory(user=user, provider=ProviderName.APPLE, device_model=None, source="MyFitnessPal")
        other = DataSourceFactory(user=user, provider=ProviderName.APPLE, device_model=None, source="Cronometer")
        for source, external_id in ((ds, "breakfast-eggs"), (ds, "breakfast-coffee"), (other, "lunch")):
            entry = _event(source, category=category)
            entry.external_id = external_id
        db.flush()

        result = merge_duplicate_data_sources(db, dry_run=False)

        assert result["duplicate_events_removed"] == 0
        assert db.query(EventRecord).filter(EventRecord.category == category).count() == 3

    @pytest.mark.parametrize("category", ["meal", "reproductive_health", "symptom", "health_event"])
    def test_merging_a_source_keeps_distinct_entries_that_share_an_interval(self, db: Session, category: str) -> None:
        unknown, target = _split_source()
        entries = [
            _event(source, category=category, external_id=external_id)
            for source, external_id in ((unknown, "a"), (unknown, "b"), (target, "c"))
        ]
        factory = DETAIL_FACTORIES[category]
        for entry in entries:
            factory(event_record=entry)
        ids = {entry.id for entry in entries}

        result = merge_duplicate_data_sources(db, dry_run=False)
        db.expire_all()

        assert (result["merged_sources"], result["failed"]) == (1, 0)
        assert {e.id for e in db.query(EventRecord).filter(EventRecord.data_source_id == target.id)} == ids
        assert {d.record_id for d in db.query(factory._meta.model)} == ids

    @pytest.mark.parametrize("category", ["meal", "reproductive_health", "symptom", "health_event"])
    @pytest.mark.parametrize("shift", [timedelta(0), timedelta(minutes=5)])
    def test_merging_a_source_drops_entries_whose_external_id_the_target_holds(
        self, db: Session, category: str, shift: timedelta
    ) -> None:
        unknown, target = _split_source()
        copy = _event(unknown, START + shift, category=category, external_id="same")
        kept = _event(target, category=category, external_id="same")
        score = HealthScoreFactory(data_source=unknown, provider=ProviderName.GARMIN, event_record_id=copy.id)
        kept_id = kept.id

        result = merge_duplicate_data_sources(db, dry_run=False)
        db.expire_all()

        assert (result["merged_sources"], result["failed"]) == (1, 0)
        assert [e.id for e in db.query(EventRecord)] == [kept_id]
        assert db.get(HealthScore, score.id).event_record_id == kept_id

    @pytest.mark.parametrize("session", ["workout", "sleep"])
    @pytest.mark.parametrize("session_in_target", [True, False])
    def test_a_symptom_and_a_session_are_never_copies_of_each_other(
        self, db: Session, session: str, session_in_target: bool
    ) -> None:
        """Also with the same external_id: the two kinds are unique by different keys."""
        unknown, target = _split_source()
        session_source, symptom_source = (target, unknown) if session_in_target else (unknown, target)
        session_event = _event(session_source, category=session, external_id="same")
        symptom = _event(symptom_source, category="symptom", external_id="same")
        DETAIL_FACTORIES[session](event_record=session_event)
        SymptomDetailsFactory(event_record=symptom)
        # What the merged-away event holds and the target's lacks would move if the two were taken for copies
        moving = symptom if session_in_target else session_event
        score = HealthScoreFactory(data_source=unknown, provider=ProviderName.GARMIN, event_record_id=moving.id)
        AggregateRepository(EventRecordAggregate).upsert(
            db,
            [
                {
                    "record_id": moving.id,
                    "series_type_definition_id": get_series_type_id(SeriesType.respiratory_rate),
                    "computed_by": ComputedBy.PROVIDER,
                    "avg": 14,
                    "count": 1,
                }
            ],
        )
        ids, moving_id, session_id = {session_event.id, symptom.id}, moving.id, session_event.id

        result = merge_duplicate_data_sources(db, dry_run=False)
        db.expire_all()

        assert (result["merged_sources"], result["failed"]) == (1, 0)
        assert {e.id for e in db.query(EventRecord).filter(EventRecord.data_source_id == target.id)} == ids
        assert [d.record_id for d in db.query(DETAIL_FACTORIES[session]._meta.model)] == [session_id]
        assert db.get(HealthScore, score.id).event_record_id == moving_id
        aggregates = db.query(EventRecordAggregate).filter(
            EventRecordAggregate.series_type_definition_id == get_series_type_id(SeriesType.respiratory_rate)
        )
        assert [a.record_id for a in aggregates] == [moving_id]

    def test_merging_a_source_moves_details_and_score_of_a_session_to_the_kept_copy(self, db: Session) -> None:
        """A kept workout without details or a score takes over those of its dropped copy."""
        unknown, target = _split_source()
        dropped, kept = _event(unknown), _event(target)
        WorkoutDetailsFactory(event_record=dropped)
        score = HealthScoreFactory(data_source=unknown, provider=ProviderName.GARMIN, event_record_id=dropped.id)
        kept_id = kept.id

        merge_duplicate_data_sources(db, dry_run=False)
        db.expire_all()

        assert [e.id for e in db.query(EventRecord)] == [kept_id]
        assert [d.record_id for d in db.query(WorkoutDetails)] == [kept_id]
        assert db.get(HealthScore, score.id).event_record_id == kept_id

    @pytest.mark.parametrize("shift", [timedelta(days=-3), timedelta(days=3)])
    def test_merging_a_source_narrows_coverage_to_the_entries_left(self, db: Session, shift: timedelta) -> None:
        unknown, target = _split_source()
        copy = _event(unknown, START + shift, category="symptom", external_id="same")
        moved = _event(unknown, START + timedelta(days=1), category="symptom", external_id="other")
        kept = _event(target, category="symptom", external_id="same")
        meal = _event(unknown, START + shift, category="meal", external_id="lunch")
        _cover(db, target, copy, moved, kept, meal)

        merge_duplicate_data_sources(db, dry_run=False)
        db.expire_all()

        assert _coverage(db, target) == {
            "symptom": (kept.start_datetime, moved.end_datetime),
            "meal": (meal.start_datetime, meal.end_datetime),
        }

    def test_a_failed_merge_leaves_coverage_as_it_was(self, db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
        unknown, target = _split_source()
        copy = _event(unknown, START + timedelta(days=3), category="symptom", external_id="same")
        _cover(db, target, copy, _event(target, category="symptom", external_id="same"))
        before = _coverage(db, target)
        refresh_events = data_type_coverage_repository.refresh_events
        narrowed = []

        def refresh_then_fail(session: Session, keys: list[tuple]) -> None:
            refresh_events(session, keys)
            session.expire_all()
            narrowed.append(_coverage(session, target))
            raise OperationalError("COMMIT", {}, Exception("connection lost"))

        monkeypatch.setattr(data_type_coverage_repository, "refresh_events", refresh_then_fail)

        result = merge_duplicate_data_sources(db, dry_run=False)
        db.expire_all()

        assert result["failed"] == 1
        assert narrowed == [{"symptom": (START, START + timedelta(hours=1))}]
        assert _coverage(db, target) == before == {"symptom": (START, copy.end_datetime)}

    def test_dry_run_leaves_coverage_as_it_was(self, db: Session) -> None:
        unknown, target = _split_source()
        copy = _event(unknown, START + timedelta(days=3), category="symptom", external_id="same")
        _cover(db, target, copy, _event(target, category="symptom", external_id="same"))

        result = merge_duplicate_data_sources(db, dry_run=True)
        db.expire_all()

        assert result["merged_sources"] == 1
        assert _coverage(db, target) == {"symptom": (START, copy.end_datetime)}

    def test_samples_move_in_batches_dropping_copies_the_target_holds(
        self, db: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(merge_module, "_BATCH_SIZE", 2)
        user = UserFactory()
        ids = {"user": user, "provider": ProviderName.GOOGLE_HEALTH, "source": "google_health_api"}
        platform = DataSourceFactory(**ids, device_model="HEALTH_KIT")
        target = DataSourceFactory(**ids, device_model=None)
        for minute in range(5):
            DataPointSeriesFactory(data_source=platform, recorded_at=START + timedelta(minutes=minute))
        for minute in range(2):
            DataPointSeriesFactory(data_source=target, recorded_at=START + timedelta(minutes=minute))
        platform_id = platform.id

        result = merge_duplicate_data_sources(db, dry_run=False)
        db.expire_all()

        assert result["merged_sources"] == 1
        assert db.query(DataSource).filter(DataSource.id == platform_id).one_or_none() is None
        assert db.query(SeriesSample).filter(SeriesSample.data_source_id == target.id).count() == 5

    def _day_row(self, source: DataSource, day: datetime, **stats: object) -> dict:
        period = CalendarPeriod.of_date(day.date())
        return {
            "data_source_id": source.id,
            "series_type_definition_id": get_series_type_id(SeriesType.steps),
            "period_kind": PeriodKind.DAY,
            "period_start": period.start,
            "period_end": period.end,
            "zone_offset": period.zone_offset,
            "computed_by": ComputedBy.PROVIDER,
            "count": 1,
            **stats,
        }

    def test_day_rows_move_with_the_samples_and_the_moved_days_are_queued(self, db: Session) -> None:
        """A provider's day values live only in the aggregate table; the target's own rows are recomputed."""
        user = UserFactory()
        unknown = DataSourceFactory(user=user, provider=ProviderName.GARMIN, device_model="unknown", source="garmin")
        target = DataSourceFactory(user=user, provider=ProviderName.GARMIN, device_model=None, source="garmin")
        DataPointSeriesFactory(data_source=unknown, recorded_at=START)
        repo = AggregateRepository(SeriesAggregate)
        repo.upsert(
            db, [self._day_row(unknown, START, sum=8000), self._day_row(unknown, START + timedelta(days=1), sum=9000)]
        )
        repo.upsert(db, [self._day_row(target, START, sum=8100)])
        pop_dirty_days(100)

        merge_duplicate_data_sources(db, dry_run=False)
        db.expire_all()

        rows = {row.period_start.date(): row.sum for row in db.query(SeriesAggregate)}
        # The day the target already held keeps the target's value; the other day moved.
        assert rows == {START.date(): 8100, (START + timedelta(days=1)).date(): 9000}
        assert all(row.data_source_id == target.id for row in db.query(SeriesAggregate))
        assert (target.id, START.date()) in pop_dirty_days(100)

    def test_days_moved_before_a_failure_are_queued_too(self, db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
        user = UserFactory()
        unknown = DataSourceFactory(user=user, provider=ProviderName.GARMIN, device_model="unknown", source="garmin")
        target = DataSourceFactory(user=user, provider=ProviderName.GARMIN, device_model=None, source="garmin")
        DataPointSeriesFactory(data_source=unknown, recorded_at=START)
        monkeypatch.setattr(merge_module, "_MERGE_STEPS", [*merge_module._MERGE_STEPS, text("SELECT 1 / 0")])
        pop_dirty_days(100)

        result = merge_duplicate_data_sources(db, dry_run=False)

        # The samples' batches were committed before the step failed; their days need the rollup regardless.
        assert result["failed"] == 1
        assert db.query(SeriesSample).one().data_source_id == target.id
        assert (target.id, START.date()) in pop_dirty_days(100)

    def test_a_dropped_events_session_values_move_to_the_kept_copy(self, db: Session) -> None:
        user = UserFactory()
        unknown = DataSourceFactory(user=user, provider=ProviderName.GARMIN, device_model="unknown", source="garmin")
        target = DataSourceFactory(user=user, provider=ProviderName.GARMIN, device_model=None, source="garmin")
        dropped, kept = _event(unknown), _event(target)
        heart_rate = get_series_type_id(SeriesType.heart_rate)
        AggregateRepository(EventRecordAggregate).upsert(
            db,
            [
                {
                    "record_id": dropped.id,
                    "series_type_definition_id": heart_rate,
                    "computed_by": ComputedBy.PROVIDER,
                    "avg": 140,
                    "count": 1,
                },
                {
                    "record_id": kept.id,
                    "series_type_definition_id": heart_rate,
                    "computed_by": ComputedBy.OPEN_WEARABLES,
                    "avg": 138,
                    "count": 100,
                },
            ],
        )

        merge_duplicate_data_sources(db, dry_run=False)
        db.expire_all()

        rows = {
            row.computed_by: row.avg
            for row in db.query(EventRecordAggregate).filter(EventRecordAggregate.record_id == kept.id)
        }
        assert rows == {ComputedBy.PROVIDER: 140, ComputedBy.OPEN_WEARABLES: 138}
        assert db.query(EventRecordAggregate).count() == 2

    def test_the_last_batch_moves_every_series_type(self, db: Session) -> None:
        """The last batch's bound is the greatest key over all its columns, not the first type's latest row."""
        user = UserFactory()
        unknown = DataSourceFactory(user=user, provider=ProviderName.GARMIN, device_model="unknown", source="garmin")
        target = DataSourceFactory(user=user, provider=ProviderName.GARMIN, device_model=None, source="garmin")
        for series_type in (
            SeriesTypeDefinitionFactory.get_or_create_heart_rate(),
            SeriesTypeDefinitionFactory.get_or_create_steps(),
        ):
            for minute in range(3):
                DataPointSeriesFactory(
                    data_source=unknown, series_type=series_type, recorded_at=START + timedelta(minutes=minute)
                )

        merge_duplicate_data_sources(db, dry_run=False)
        db.expire_all()

        assert db.query(SeriesSample).filter(SeriesSample.data_source_id == target.id).count() == 6

    def test_duplicate_events_are_removed_in_batches(self, db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(merge_module, "_BATCH_SIZE", 2)
        user = UserFactory()
        legacy = DataSourceFactory(user=user, provider=ProviderName.APPLE, device_model="Watch6,2", source="apple")
        writer = DataSourceFactory(
            user=user, provider=ProviderName.APPLE, device_model="Watch6,2", source="Apple Watch"
        )
        for day in range(5):
            _event(legacy, START + timedelta(days=day), category="sleep")
            _event(writer, START + timedelta(days=day), category="sleep")

        result = merge_duplicate_data_sources(db, dry_run=False)

        assert result["duplicate_events_removed"] == 5
        assert db.query(EventRecord).filter(EventRecord.data_source_id == legacy.id).count() == 0
        assert db.query(EventRecord).filter(EventRecord.data_source_id == writer.id).count() == 5

    def test_score_of_best_ranked_copy_moves_when_several_copies_have_one(self, db: Session) -> None:
        user = UserFactory()
        kept_source = DataSourceFactory(
            user=user, provider=ProviderName.APPLE, device_model="Watch6,2", source="Apple Watch"
        )
        named = DataSourceFactory(user=user, provider=ProviderName.APPLE, device_model=None, source="Health")
        legacy = DataSourceFactory(user=user, provider=ProviderName.APPLE, device_model=None, source="apple")
        kept = _event(kept_source, category="sleep")
        best_copy, worse_copy = _event(named, category="sleep"), _event(legacy, category="sleep")
        best_score = HealthScoreFactory(data_source=named, provider=ProviderName.APPLE, event_record_id=best_copy.id)
        HealthScoreFactory(data_source=legacy, provider=ProviderName.APPLE, event_record_id=worse_copy.id)

        result = merge_duplicate_data_sources(db, dry_run=False)
        db.expire_all()

        assert result["duplicate_events_removed"] == 2
        assert [s.id for s in db.query(HealthScore).filter(HealthScore.event_record_id == kept.id)] == [best_score.id]

    def test_dry_run_changes_nothing_and_rerun_is_noop(self, db: Session) -> None:
        ds = DataSourceFactory(provider=ProviderName.POLAR, device_model=None, source=None)

        dry = merge_duplicate_data_sources(db, dry_run=True)
        assert dry["renamed_sources"] == 1
        assert db.get(DataSource, ds.id).source is None

        merge_duplicate_data_sources(db, dry_run=False)
        rerun = merge_duplicate_data_sources(db, dry_run=False)
        db.expire_all()

        assert db.get(DataSource, ds.id).source == "polar"
        assert not any(rerun.values())
