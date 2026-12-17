"""Apple Health XML import preserves zone_offset so daily summaries bucket by local day."""

from datetime import date, datetime, timezone
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.integrations import rollup_queue
from app.integrations.celery.tasks.process_xml_upload_task import _import_xml_data
from app.models import ArchivalSetting, DataSource, EventRecord, SeriesAggregate, SeriesSample
from app.schemas.enums import ComputedBy, EventCategory, PeriodKind, SeriesType, get_series_type_id
from app.schemas.model_crud.activities import TimeSeriesSampleCreate
from app.services.providers.apple.apple_xml.xml_service import XMLService
from app.services.timeseries_service import timeseries_service
from tests.factories import (
    ApiKeyFactory,
    SeriesTypeDefinitionFactory,
    UserFactory,
    provider_day,
    roll_up_everything,
)
from tests.utils import api_key_headers


def _record(record_type: str, start_date: str, end_date: str, value: str, unit: str) -> dict[str, Any]:
    return {
        "type": record_type,
        "sourceName": "iPhone",
        "startDate": start_date,
        "endDate": end_date,
        "value": value,
        "unit": unit,
    }


class TestAppleXmlZoneOffsetParsing:
    """Unit tests verifying XMLService extracts ISO zone_offset on records, workouts, and sleep."""

    @pytest.fixture
    def service(self) -> XMLService:
        return XMLService(Path("export.xml"))

    @pytest.mark.parametrize(
        ("xml_offset", "expected_offset"),
        [
            ("+0530", "+05:30"),
            ("+0800", "+08:00"),
            ("-0400", "-04:00"),
            ("-0330", "-03:30"),
            ("+0000", "+00:00"),
        ],
    )
    @pytest.mark.parametrize(
        ("record_type", "unit", "value"),
        [
            ("HKQuantityTypeIdentifierStepCount", "count", "350"),
            ("HKQuantityTypeIdentifierHeartRate", "count/min", "72"),
            ("HKQuantityTypeIdentifierActiveEnergyBurned", "kcal", "12.5"),
        ],
    )
    def test_create_record_sets_zone_offset(
        self,
        service: XMLService,
        xml_offset: str,
        expected_offset: str,
        record_type: str,
        unit: str,
        value: str,
    ) -> None:
        doc = _record(
            record_type,
            f"2026-09-22 00:30:00 {xml_offset}",
            f"2026-09-22 00:35:00 {xml_offset}",
            value,
            unit,
        )
        sample = service._create_record(doc, uuid4())

        assert sample is not None
        assert sample.zone_offset == expected_offset

    @pytest.mark.parametrize(
        ("xml_offset", "expected_offset"),
        [("+0530", "+05:30"), ("-0400", "-04:00"), ("+0000", "+00:00")],
    )
    def test_create_workout_sets_zone_offset(
        self,
        service: XMLService,
        xml_offset: str,
        expected_offset: str,
    ) -> None:
        doc = {
            "workoutActivityType": "HKWorkoutActivityTypeRunning",
            "duration": "30",
            "durationUnit": "min",
            "sourceName": "Apple Watch",
            "startDate": f"2026-09-22 00:30:00 {xml_offset}",
            "endDate": f"2026-09-22 01:00:00 {xml_offset}",
        }
        record, _ = service._create_workout(doc, uuid4())

        assert record.zone_offset == expected_offset

    @pytest.mark.parametrize(
        ("xml_offset", "expected_offset"),
        [("+0530", "+05:30"), ("-0400", "-04:00"), ("+0000", "+00:00")],
    )
    def test_normalize_sleep_record_sets_zone_offset(
        self,
        service: XMLService,
        xml_offset: str,
        expected_offset: str,
    ) -> None:
        doc = {
            "type": "HKCategoryTypeIdentifierSleepAnalysis",
            "sourceName": "Apple Watch",
            "startDate": f"2026-09-22 00:30:00 {xml_offset}",
            "endDate": f"2026-09-22 01:30:00 {xml_offset}",
            "value": "HKCategoryValueSleepAnalysisAsleepDeep",
        }
        sleep_record = service._normalize_sleep_record(doc)

        assert sleep_record is not None
        assert sleep_record.zoneOffset == expected_offset

    def test_parse_xml_preserves_zone_offset_across_all_collections(self) -> None:
        export_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<HealthData locale="en_IN">
 <Record type="HKQuantityTypeIdentifierStepCount" sourceName="iPhone" unit="count"
  startDate="2026-09-22 00:30:00 +0530" endDate="2026-09-22 00:40:00 +0530" value="400"/>
 <Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Apple Watch"
  startDate="2026-09-21 23:15:00 +0530" endDate="2026-09-22 01:00:00 +0530"
  value="HKCategoryValueSleepAnalysisAsleepCore"/>
 <Workout workoutActivityType="HKWorkoutActivityTypeRunning" duration="30" durationUnit="min" sourceName="Apple Watch"
  startDate="2026-09-22 06:00:00 +0530" endDate="2026-09-22 06:30:00 +0530"/>
</HealthData>
"""
        service = XMLService(BytesIO(export_xml))
        chunks = list(service.parse_xml(str(uuid4())))

        records = [r for ts, _, _ in chunks for r in ts]
        workouts = [w for _, ws, _ in chunks for w in ws]
        sleep_records = [s for _, _, req in chunks for s in req.data.sleep]

        assert len(records) == 1
        assert records[0].series_type == SeriesType.steps
        assert records[0].zone_offset == "+05:30"

        assert len(workouts) == 1
        assert workouts[0][0].zone_offset == "+05:30"

        assert len(sleep_records) == 1
        assert sleep_records[0].zoneOffset == "+05:30"


class TestAppleXmlZoneOffsetSummaries:
    """End-to-end DB + API tests verifying XML imports bucket daily summaries by local day."""

    def test_positive_offset_after_local_midnight_counts_on_local_day(
        self,
        client: TestClient,
        db: Session,
        tmp_path: Path,
    ) -> None:
        """Issue #1712 repro: steps at 2026-09-22 00:30 +0530 (2026-09-21 19:00 UTC) must land on Sep 22."""
        SeriesTypeDefinitionFactory.get_or_create_steps()
        user = UserFactory()
        api_key = ApiKeyFactory()

        # Include a second sleep session the next night so the first session finalizes via gap detection.
        xml_file = tmp_path / "export_plus_0530.xml"
        xml_file.write_bytes(
            b"""<?xml version="1.0" encoding="UTF-8"?>
<HealthData locale="en_IN">
 <Record type="HKQuantityTypeIdentifierStepCount" sourceName="iPhone" unit="count"
  startDate="2026-09-22 00:30:00 +0530" endDate="2026-09-22 00:40:00 +0530" value="450"/>
 <Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Apple Watch"
  startDate="2026-09-21 23:00:00 +0530" endDate="2026-09-22 06:30:00 +0530"
  value="HKCategoryValueSleepAnalysisAsleepCore"/>
 <Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Apple Watch"
  startDate="2026-09-22 23:00:00 +0530" endDate="2026-09-23 06:30:00 +0530"
  value="HKCategoryValueSleepAnalysisAsleepCore"/>
 <Workout workoutActivityType="HKWorkoutActivityTypeRunning" duration="30" durationUnit="min" sourceName="Apple Watch"
  startDate="2026-09-22 01:00:00 +0530" endDate="2026-09-22 01:30:00 +0530"/>
</HealthData>
"""
        )

        _import_xml_data(db, str(xml_file), str(user.id))
        roll_up_everything(db)

        response = client.get(
            f"/api/v1/users/{user.id}/summaries/activity",
            headers=api_key_headers(api_key.plain_key),
            params={"start_date": "2026-09-21", "end_date": "2026-09-22"},
        )
        assert response.status_code == 200
        by_date = {row["date"]: row for row in response.json()["data"]}
        assert "2026-09-22" in by_date
        assert by_date["2026-09-22"]["steps"] == 450
        assert "2026-09-21" not in by_date

        # Persisted workout and sleep EventRecords both retain "+05:30".
        events = (
            db.query(EventRecord)
            .join(DataSource, EventRecord.data_source_id == DataSource.id)
            .filter(DataSource.user_id == user.id)
            .all()
        )
        workouts = [e for e in events if e.category == EventCategory.WORKOUT]
        sleeps = [e for e in events if e.category == EventCategory.SLEEP]
        assert len(workouts) == 1
        assert workouts[0].zone_offset == "+05:30"
        assert len(sleeps) >= 1
        assert all(s.zone_offset == "+05:30" for s in sleeps)

    def test_negative_offset_before_local_midnight_counts_on_local_day(
        self,
        client: TestClient,
        db: Session,
        tmp_path: Path,
    ) -> None:
        """Evening steps at 2026-09-21 22:30 -0400 (2026-09-22 02:30 UTC) must stay on Sep 21."""
        SeriesTypeDefinitionFactory.get_or_create_steps()
        user = UserFactory()
        api_key = ApiKeyFactory()

        xml_file = tmp_path / "export_minus_0400.xml"
        xml_file.write_bytes(
            b"""<?xml version="1.0" encoding="UTF-8"?>
<HealthData locale="en_US">
 <Record type="HKQuantityTypeIdentifierStepCount" sourceName="iPhone" unit="count"
  startDate="2026-09-21 22:30:00 -0400" endDate="2026-09-21 22:45:00 -0400" value="600"/>
</HealthData>
"""
        )

        _import_xml_data(db, str(xml_file), str(user.id))
        roll_up_everything(db)

        response = client.get(
            f"/api/v1/users/{user.id}/summaries/activity",
            headers=api_key_headers(api_key.plain_key),
            params={"start_date": "2026-09-21", "end_date": "2026-09-22"},
        )
        assert response.status_code == 200
        by_date = {row["date"]: row for row in response.json()["data"]}
        assert "2026-09-21" in by_date
        assert by_date["2026-09-21"]["steps"] == 600
        assert "2026-09-22" not in by_date

    def test_reimport_after_upgrade_clears_stale_old_day_and_preserves_unrelated_aggregates(
        self,
        client: TestClient,
        db: Session,
        tmp_path: Path,
    ) -> None:
        """Reimporting an XML after upgrade removes the stale UTC-day step aggregate when its last sample moves,
        while preserving unrelated series types on that day and unrelated provider aggregates."""
        SeriesTypeDefinitionFactory.get_or_create_steps()
        SeriesTypeDefinitionFactory.get_or_create_heart_rate()
        user = UserFactory()
        api_key = ApiKeyFactory()

        # 1. Pre-upgrade state: 450 steps at 2026-09-22 00:30 +0530 (2026-09-21 19:00 UTC) stored with NULL offset,
        # plus an unrelated heart-rate reading on 2026-09-21 12:00 UTC.
        timeseries_service.bulk_create_samples(
            db,
            [
                TimeSeriesSampleCreate(
                    user_id=user.id,
                    source="apple_health_xml",
                    recorded_at=datetime(2026, 9, 21, 19, 0, 0, tzinfo=timezone.utc),
                    zone_offset=None,
                    window_seconds=600,
                    value=Decimal("450"),
                    series_type=SeriesType.steps,
                ),
                TimeSeriesSampleCreate(
                    user_id=user.id,
                    source="apple_health_xml",
                    recorded_at=datetime(2026, 9, 21, 12, 0, 0, tzinfo=timezone.utc),
                    zone_offset=None,
                    value=Decimal("68"),
                    series_type=SeriesType.heart_rate,
                ),
            ],
        )
        db.commit()
        roll_up_everything(db)

        source = db.query(DataSource).filter(DataSource.user_id == user.id).one()
        # Add an unrelated provider-computed day aggregate on 2026-09-20 that must stay untouched.
        provider_day(db, source, SeriesType.steps, date(2026, 9, 20), sum=Decimal("1000"), count=1)
        db.commit()

        # Before reimport: the 450 steps sit on 2026-09-21 (the old bug).
        before = client.get(
            f"/api/v1/users/{user.id}/summaries/activity",
            headers=api_key_headers(api_key.plain_key),
            params={"start_date": "2026-09-21", "end_date": "2026-09-22"},
        )
        assert before.status_code == 200
        before_by_date = {row["date"]: row for row in before.json()["data"]}
        assert before_by_date["2026-09-21"]["steps"] == 450
        assert "2026-09-22" not in before_by_date

        # 2. Post-upgrade reimport of the same XML record now populates zone_offset="+05:30".
        xml_file = tmp_path / "reimport_plus_0530.xml"
        xml_file.write_bytes(
            b"""<?xml version="1.0" encoding="UTF-8"?>
<HealthData locale="en_IN">
 <Record type="HKQuantityTypeIdentifierStepCount" sourceName="iPhone" unit="count"
  startDate="2026-09-22 00:30:00 +0530" endDate="2026-09-22 00:40:00 +0530" value="450"/>
</HealthData>
"""
        )
        _import_xml_data(db, str(xml_file), str(user.id))
        roll_up_everything(db)

        # 3. After reimport: 2026-09-22 has 450 steps; 2026-09-21 has no steps left (only unrelated HR).
        after = client.get(
            f"/api/v1/users/{user.id}/summaries/activity",
            headers=api_key_headers(api_key.plain_key),
            params={"start_date": "2026-09-21", "end_date": "2026-09-22"},
        )
        assert after.status_code == 200
        after_by_date = {row["date"]: row for row in after.json()["data"]}
        assert after_by_date["2026-09-22"]["steps"] == 450
        assert "2026-09-21" not in after_by_date or after_by_date["2026-09-21"]["steps"] is None

        # Verify DB aggregates directly: only 1 open_wearables step aggregate (Sep 22), HR on Sep 21 intact,
        # and provider aggregate on Sep 20 intact.
        step_type_id = get_series_type_id(SeriesType.steps)
        hr_type_id = get_series_type_id(SeriesType.heart_rate)
        ow_step_aggs = (
            db.query(SeriesAggregate)
            .filter(
                SeriesAggregate.data_source_id == source.id,
                SeriesAggregate.series_type_definition_id == step_type_id,
                SeriesAggregate.computed_by == ComputedBy.OPEN_WEARABLES,
                SeriesAggregate.period_kind == PeriodKind.DAY,
            )
            .all()
        )
        assert len(ow_step_aggs) == 1
        assert ow_step_aggs[0].zone_offset == "+05:30"
        assert ow_step_aggs[0].sum == Decimal("450")

        hr_aggs = (
            db.query(SeriesAggregate)
            .filter(
                SeriesAggregate.data_source_id == source.id,
                SeriesAggregate.series_type_definition_id == hr_type_id,
                SeriesAggregate.period_kind == PeriodKind.DAY,
            )
            .all()
        )
        assert len(hr_aggs) == 1

        provider_aggs = (
            db.query(SeriesAggregate)
            .filter(
                SeriesAggregate.data_source_id == source.id,
                SeriesAggregate.series_type_definition_id == step_type_id,
                SeriesAggregate.computed_by == ComputedBy.PROVIDER,
            )
            .all()
        )
        assert len(provider_aggs) == 1

    def test_reimport_rebuilds_old_day_when_other_samples_remain(
        self,
        client: TestClient,
        db: Session,
        tmp_path: Path,
    ) -> None:
        """When only some samples move off the old UTC day, the old day is rebuilt with its remaining samples."""
        SeriesTypeDefinitionFactory.get_or_create_steps()
        user = UserFactory()
        api_key = ApiKeyFactory()

        # Pre-upgrade: both 10:00 +0530 (04:30 UTC) and next-day 00:30 +0530 (19:00 UTC) rolled up onto Sep 21 -> 750.
        timeseries_service.bulk_create_samples(
            db,
            [
                TimeSeriesSampleCreate(
                    user_id=user.id,
                    source="apple_health_xml",
                    recorded_at=datetime(2026, 9, 21, 4, 30, 0, tzinfo=timezone.utc),
                    zone_offset=None,
                    window_seconds=600,
                    value=Decimal("300"),
                    series_type=SeriesType.steps,
                ),
                TimeSeriesSampleCreate(
                    user_id=user.id,
                    source="apple_health_xml",
                    recorded_at=datetime(2026, 9, 21, 19, 0, 0, tzinfo=timezone.utc),
                    zone_offset=None,
                    window_seconds=600,
                    value=Decimal("450"),
                    series_type=SeriesType.steps,
                ),
            ],
        )
        db.commit()
        roll_up_everything(db)

        xml_file = tmp_path / "reimport_split.xml"
        xml_file.write_bytes(
            b"""<?xml version="1.0" encoding="UTF-8"?>
<HealthData locale="en_IN">
 <Record type="HKQuantityTypeIdentifierStepCount" sourceName="iPhone" unit="count"
  startDate="2026-09-21 10:00:00 +0530" endDate="2026-09-21 10:10:00 +0530" value="300"/>
 <Record type="HKQuantityTypeIdentifierStepCount" sourceName="iPhone" unit="count"
  startDate="2026-09-22 00:30:00 +0530" endDate="2026-09-22 00:40:00 +0530" value="450"/>
</HealthData>
"""
        )
        _import_xml_data(db, str(xml_file), str(user.id))
        roll_up_everything(db)

        response = client.get(
            f"/api/v1/users/{user.id}/summaries/activity",
            headers=api_key_headers(api_key.plain_key),
            params={"start_date": "2026-09-21", "end_date": "2026-09-22"},
        )
        assert response.status_code == 200
        by_date = {row["date"]: row for row in response.json()["data"]}
        assert by_date["2026-09-21"]["steps"] == 300
        assert by_date["2026-09-22"]["steps"] == 450

    def test_reimport_preserves_frozen_old_day_aggregate(
        self,
        db: Session,
        tmp_path: Path,
    ) -> None:
        """Retention-frozen days (before archival deleted_before) keep their stored aggregates on offset change."""
        SeriesTypeDefinitionFactory.get_or_create_steps()
        user = UserFactory()

        timeseries_service.bulk_create_samples(
            db,
            [
                TimeSeriesSampleCreate(
                    user_id=user.id,
                    source="apple_health_xml",
                    recorded_at=datetime(2026, 9, 21, 19, 0, 0, tzinfo=timezone.utc),
                    zone_offset=None,
                    window_seconds=600,
                    value=Decimal("450"),
                    series_type=SeriesType.steps,
                ),
            ],
        )
        db.commit()
        roll_up_everything(db)

        setting = db.query(ArchivalSetting).filter(ArchivalSetting.id == 1).one_or_none()
        if setting is None:
            setting = ArchivalSetting(id=1, deleted_before=date(2026, 9, 25))
            db.add(setting)
        else:
            setting.deleted_before = date(2026, 9, 25)
        db.commit()

        xml_file = tmp_path / "reimport_frozen.xml"
        xml_file.write_bytes(
            b"""<?xml version="1.0" encoding="UTF-8"?>
<HealthData locale="en_IN">
 <Record type="HKQuantityTypeIdentifierStepCount" sourceName="iPhone" unit="count"
  startDate="2026-09-22 00:30:00 +0530" endDate="2026-09-22 00:40:00 +0530" value="450"/>
</HealthData>
"""
        )
        _import_xml_data(db, str(xml_file), str(user.id))

        source = db.query(DataSource).filter(DataSource.user_id == user.id).one()
        step_type_id = get_series_type_id(SeriesType.steps)
        aggs = (
            db.query(SeriesAggregate)
            .filter(
                SeriesAggregate.data_source_id == source.id,
                SeriesAggregate.series_type_definition_id == step_type_id,
                SeriesAggregate.computed_by == ComputedBy.OPEN_WEARABLES,
                SeriesAggregate.period_kind == PeriodKind.DAY,
            )
            .all()
        )
        # Frozen Sep 21 row was not deleted.
        assert len(aggs) == 1
        assert aggs[0].zone_offset == "+00:00"
        assert aggs[0].sum == Decimal("450")

    def test_reimport_rebuilds_old_day_transactionally_when_post_commit_redis_enqueue_fails(
        self,
        db: Session,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Remaining samples on the old day stay aggregated even if the post-commit Redis enqueue fails."""
        SeriesTypeDefinitionFactory.get_or_create_steps()
        user = UserFactory()

        timeseries_service.bulk_create_samples(
            db,
            [
                TimeSeriesSampleCreate(
                    user_id=user.id,
                    source="apple_health_xml",
                    recorded_at=datetime(2026, 9, 21, 4, 30, 0, tzinfo=timezone.utc),
                    zone_offset=None,
                    window_seconds=600,
                    value=Decimal("300"),
                    series_type=SeriesType.steps,
                ),
                TimeSeriesSampleCreate(
                    user_id=user.id,
                    source="apple_health_xml",
                    recorded_at=datetime(2026, 9, 21, 19, 0, 0, tzinfo=timezone.utc),
                    zone_offset=None,
                    window_seconds=600,
                    value=Decimal("450"),
                    series_type=SeriesType.steps,
                ),
            ],
        )
        db.commit()
        roll_up_everything(db)

        real_redis = rollup_queue.get_redis_client()

        class _FailingPipelineRedis:
            def __getattr__(self, name: str) -> Any:
                return getattr(real_redis, name)

            def pipeline(self) -> Any:
                raise RuntimeError("redis enqueue down")

        monkeypatch.setattr(rollup_queue, "get_redis_client", lambda: _FailingPipelineRedis())

        xml_file = tmp_path / "reimport_redis_enqueue_fail.xml"
        xml_file.write_bytes(
            b"""<?xml version="1.0" encoding="UTF-8"?>
<HealthData locale="en_IN">
 <Record type="HKQuantityTypeIdentifierStepCount" sourceName="iPhone" unit="count"
  startDate="2026-09-21 10:00:00 +0530" endDate="2026-09-21 10:10:00 +0530" value="300"/>
 <Record type="HKQuantityTypeIdentifierStepCount" sourceName="iPhone" unit="count"
  startDate="2026-09-22 00:30:00 +0530" endDate="2026-09-22 00:40:00 +0530" value="450"/>
</HealthData>
"""
        )
        # Do NOT call roll_up_everything afterwards: the old day must already be rebuilt transactionally.
        _import_xml_data(db, str(xml_file), str(user.id))

        source = db.query(DataSource).filter(DataSource.user_id == user.id).one()
        step_type_id = get_series_type_id(SeriesType.steps)
        aggs = (
            db.query(SeriesAggregate)
            .filter(
                SeriesAggregate.data_source_id == source.id,
                SeriesAggregate.series_type_definition_id == step_type_id,
                SeriesAggregate.computed_by == ComputedBy.OPEN_WEARABLES,
                SeriesAggregate.period_kind == PeriodKind.DAY,
            )
            .all()
        )
        assert len(aggs) == 1
        assert aggs[0].sum == Decimal("300")
        assert aggs[0].zone_offset == "+05:30"

    def test_reimport_preserves_per_source_frozen_old_day_aggregate(
        self,
        db: Session,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Per-source partial retention mark protects old-day aggregates ahead of global deleted_before."""
        SeriesTypeDefinitionFactory.get_or_create_steps()
        user = UserFactory()

        timeseries_service.bulk_create_samples(
            db,
            [
                TimeSeriesSampleCreate(
                    user_id=user.id,
                    source="apple_health_xml",
                    recorded_at=datetime(2026, 9, 21, 19, 0, 0, tzinfo=timezone.utc),
                    zone_offset=None,
                    window_seconds=600,
                    value=Decimal("450"),
                    series_type=SeriesType.steps,
                ),
            ],
        )
        db.commit()
        roll_up_everything(db)

        setting = db.query(ArchivalSetting).filter(ArchivalSetting.id == 1).one_or_none()
        if setting is None:
            setting = ArchivalSetting(id=1, deleted_before=date(2026, 9, 20))
            db.add(setting)
        else:
            setting.deleted_before = date(2026, 9, 20)
        db.commit()

        monkeypatch.setattr(
            "app.repositories.data_point_series_repository.source_deleted_before",
            lambda _source_id: date(2026, 9, 25),
        )

        xml_file = tmp_path / "reimport_source_frozen.xml"
        xml_file.write_bytes(
            b"""<?xml version="1.0" encoding="UTF-8"?>
<HealthData locale="en_IN">
 <Record type="HKQuantityTypeIdentifierStepCount" sourceName="iPhone" unit="count"
  startDate="2026-09-22 00:30:00 +0530" endDate="2026-09-22 00:40:00 +0530" value="450"/>
</HealthData>
"""
        )
        _import_xml_data(db, str(xml_file), str(user.id))

        source = db.query(DataSource).filter(DataSource.user_id == user.id).one()
        step_type_id = get_series_type_id(SeriesType.steps)
        aggs = (
            db.query(SeriesAggregate)
            .filter(
                SeriesAggregate.data_source_id == source.id,
                SeriesAggregate.series_type_definition_id == step_type_id,
                SeriesAggregate.computed_by == ComputedBy.OPEN_WEARABLES,
                SeriesAggregate.period_kind == PeriodKind.DAY,
            )
            .all()
        )
        assert len(aggs) == 1
        assert aggs[0].zone_offset == "+00:00"
        assert aggs[0].sum == Decimal("450")

    def test_reimport_rolls_back_when_source_retention_lookup_fails(
        self,
        db: Session,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """If Redis fails while reading per-source retention floor, the error propagates so nothing is deleted."""
        SeriesTypeDefinitionFactory.get_or_create_steps()
        user = UserFactory()

        recorded_at = datetime(2026, 9, 21, 19, 0, 0, tzinfo=timezone.utc)
        timeseries_service.bulk_create_samples(
            db,
            [
                TimeSeriesSampleCreate(
                    user_id=user.id,
                    source="apple_health_xml",
                    recorded_at=recorded_at,
                    zone_offset=None,
                    window_seconds=600,
                    value=Decimal("450"),
                    series_type=SeriesType.steps,
                ),
            ],
        )
        db.commit()
        roll_up_everything(db)
        db.commit()

        def _raise_redis_down(_source_id: Any) -> date | None:
            raise RuntimeError("redis unavailable")

        monkeypatch.setattr("app.repositories.data_point_series_repository.source_deleted_before", _raise_redis_down)

        with pytest.raises(RuntimeError, match="redis unavailable"):
            timeseries_service.bulk_create_samples(
                db,
                [
                    TimeSeriesSampleCreate(
                        user_id=user.id,
                        source="apple_health_xml",
                        recorded_at=recorded_at,
                        zone_offset="+05:30",
                        window_seconds=600,
                        value=Decimal("450"),
                        series_type=SeriesType.steps,
                    ),
                ],
            )
        db.rollback()

        source = db.query(DataSource).filter(DataSource.user_id == user.id).one()
        step_type_id = get_series_type_id(SeriesType.steps)
        sample = (
            db.query(SeriesSample)
            .filter(
                SeriesSample.data_source_id == source.id,
                SeriesSample.series_type_definition_id == step_type_id,
                SeriesSample.recorded_at == recorded_at,
            )
            .one()
        )
        assert sample.zone_offset is None

        aggs = (
            db.query(SeriesAggregate)
            .filter(
                SeriesAggregate.data_source_id == source.id,
                SeriesAggregate.series_type_definition_id == step_type_id,
                SeriesAggregate.computed_by == ComputedBy.OPEN_WEARABLES,
                SeriesAggregate.period_kind == PeriodKind.DAY,
            )
            .all()
        )
        assert len(aggs) == 1
        assert aggs[0].zone_offset == "+00:00"
        assert aggs[0].sum == Decimal("450")
