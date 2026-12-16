"""Apple Health XML import preserves zone_offset so daily summaries bucket by local day."""

from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.integrations.celery.tasks.process_xml_upload_task import _import_xml_data
from app.models import DataSource, EventRecord
from app.schemas.enums import EventCategory, SeriesType
from app.services.providers.apple.apple_xml.xml_service import XMLService
from tests.factories import ApiKeyFactory, SeriesTypeDefinitionFactory, UserFactory, roll_up_everything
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
