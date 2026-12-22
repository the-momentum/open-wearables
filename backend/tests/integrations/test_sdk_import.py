"""
Integration tests for Apple SDK (HealthKit) data import.

Tests the full import flow for Apple HealthKit data via SDK.
"""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, create_autospec, patch
from uuid import UUID, uuid4

import pytest
import redis
from celery import Celery
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from app.constants.celery_tasks import CeleryTask
from app.constants.series_types.sdk import get_series_type_from_metric_type
from app.integrations.rollup_queue import mark_source_deleted_before
from app.models import (
    DataSource,
    EventRecord,
    EventRecordAggregate,
    MealDetails,
    ReproductiveHealthDetails,
    SeriesAggregate,
    SeriesSample,
    WorkoutDetails,
)
from app.models.archival_setting import ArchivalSetting
from app.repositories import DataPointSeriesRepository
from app.repositories.series_rollup_repository import SeriesRollupRepository
from app.schemas.enums import ComputedBy, PeriodKind, ProviderName, SeriesType, get_series_type_id
from app.schemas.enums.series_types import get_series_type_from_id
from app.schemas.model_crud.activities import EventRecordQueryParams, TimeSeriesSampleCreate
from app.schemas.providers.mobile_sdk import SyncRequest as SDKSyncRequest
from app.services.event_record_service import event_record_service
from app.services.sdk.import_service import ImportService, _parse_sync_request
from tests.factories import DataSourceFactory, EventRecordFactory, UserFactory

SDK_ENVELOPE: dict[str, str] = {
    "provider": "apple",
    "sdkVersion": "1.0.0",
    "syncTimestamp": "2025-04-10T12:00:00Z",
}


@pytest.fixture(autouse=True)
def mock_sleep_redis() -> Any:
    """Mock Redis client and Celery task in sleep_service to prevent connection errors."""
    mock_redis = MagicMock(spec=redis.Redis)
    mock_redis.get.return_value = None
    mock_redis.set.return_value = True
    mock_redis.expire.return_value = True
    mock_redis.sadd.return_value = 1
    mock_redis.srem.return_value = 1

    with (
        patch("app.services.sdk.sleep_service.get_redis_client", autospec=True) as mock_get_redis,
        patch("app.services.sdk.sleep_service.celery_app", autospec=True),
    ):
        mock_get_redis.return_value = mock_redis
        yield mock_redis


class TestAppleSDKImport:
    """Tests for Apple SDK (HealthKit) import functionality."""

    @pytest.fixture
    def import_service(self) -> ImportService:
        """Create HealthKit import service instance."""
        return ImportService()

    @pytest.fixture
    def sample_sdk_payload(self) -> dict[str, Any]:
        """Sample Apple SDK payload with records, sleep, and workouts."""
        return {
            **SDK_ENVELOPE,
            "data": {
                "records": [
                    {
                        "id": "ED008640-6873-4647-92B2-24F7680014A0",
                        "type": "HKQuantityTypeIdentifierStepCount",
                        "unit": "count",
                        "value": 66,
                        "startDate": "2022-05-28T23:56:11Z",
                        "endDate": "2022-05-29T00:02:58Z",
                        "source": {
                            "name": "iPhone",
                            "bundleIdentifier": "com.apple.health",
                            "deviceManufacturer": "Apple Inc.",
                            "deviceModel": "iPhone",
                            "productType": "iPhone10,5",
                            "deviceHardwareVersion": "iPhone10,5",
                            "deviceSoftwareVersion": "15.4.1",
                            "operatingSystemVersion": {
                                "majorVersion": 15,
                                "minorVersion": 4,
                                "patchVersion": 1,
                            },
                        },
                    }
                ],
                "sleep": [
                    {
                        "id": "E3D5647B-2B0E-43AA-BE3F-9FAD43D35581",
                        "stage": "inBed",
                        "startDate": "2025-04-02T21:50:46Z",
                        "endDate": "2025-04-02T21:50:50Z",
                        "source": {
                            "name": "Test iPhone",
                            "bundleIdentifier": "com.apple.health",
                            "deviceManufacturer": "Apple Inc.",
                            "deviceModel": "iPhone",
                            "productType": "iPhone15,2",
                            "deviceSoftwareVersion": "17.6.1",
                            "operatingSystemVersion": {
                                "majorVersion": 17,
                                "minorVersion": 6,
                                "patchVersion": 1,
                            },
                        },
                    }
                ],
                "workouts": [
                    {
                        "id": "801B68D7-F4AA-4A23-BD26-A3BA1BA6B08D",
                        "type": "walking",
                        "startDate": "2025-03-25T17:27:00Z",
                        "endDate": "2025-03-25T18:51:24Z",
                        "source": {
                            "name": "Test Apple Watch",
                            "bundleIdentifier": "com.apple.health",
                            "deviceManufacturer": "Apple Inc.",
                            "deviceModel": "Watch",
                            "productType": "Watch7,5",
                            "deviceHardwareVersion": "Watch7,5",
                            "deviceSoftwareVersion": "10.3.1",
                            "operatingSystemVersion": {
                                "majorVersion": 10,
                                "minorVersion": 3,
                                "patchVersion": 1,
                            },
                        },
                        "values": [
                            {"type": "duration", "unit": "s", "value": 1683.27},
                            {"type": "activeEnergyBurned", "unit": "kcal", "value": 131.41},
                            {"type": "basalEnergyBurned", "unit": "kcal", "value": 48.59},
                            {"type": "distance", "unit": "m", "value": 2165.35},
                            {"type": "minHeartRate", "unit": "bpm", "value": 77},
                            {"type": "averageHeartRate", "unit": "bpm", "value": 121.49},
                            {"type": "maxHeartRate", "unit": "bpm", "value": 141},
                            {"type": "elevationAscended", "unit": "m", "value": 15.57},
                            {"type": "averageMETs", "unit": "kcal/kg/hr", "value": 1.6},
                            {"type": "indoorWorkout", "unit": "bool", "value": False},
                            {"type": "weatherTemperature", "unit": "degC", "value": 11.19},
                            {"type": "weatherHumidity", "unit": "%", "value": 66},
                        ],
                    }
                ],
            },
        }

    def test_import_workout_with_statistics(
        self,
        db: Session,
        import_service: ImportService,
        sample_sdk_payload: dict[str, Any],
    ) -> None:
        """Test importing workout with full statistics (HR, distance, energy)."""
        user = UserFactory()
        user_id = str(user.id)

        result = import_service.load_data(db, sample_sdk_payload, user_id)

        assert result["workouts_saved"] == 1

        workout = db.query(EventRecord).filter(EventRecord.category == "workout").first()
        assert workout is not None
        assert workout.type == "walking"
        assert workout.duration_seconds == 1683

        details = db.query(WorkoutDetails).filter(WorkoutDetails.record_id == workout.id).first()
        assert details is not None
        assert details.heart_rate_min == 77
        assert details.heart_rate_max == 141
        assert details.heart_rate_avg == Decimal("121.49")
        assert details.distance == Decimal("2165.35")
        assert details.energy_burned == Decimal("180.00")  # 131.41 + 48.59
        assert details.total_elevation_gain == Decimal("15.57")

    def test_sleep_a_busy_lock_keeps_out_is_saved_by_a_retrying_task(
        self,
        db: Session,
        import_service: ImportService,
        sample_sdk_payload: dict[str, Any],
        mock_sleep_redis: MagicMock,
    ) -> None:
        """Another batch of the user holds the sleep lock: the rest is saved now, the sleep goes to a task."""
        mock_sleep_redis.lock.return_value.acquire.return_value = False

        # The autouse fixture has already autospecced celery_app, so a nested autospec would fail.
        with patch("app.services.sdk.sleep_service.celery_app", new=create_autospec(Celery, instance=True)) as celery:
            result = import_service.load_data(db, sample_sdk_payload, str(UserFactory().id))

        assert (result["workouts_saved"], result["sleep_saved"], result["dropped"]) == (1, 0, [])
        task, (request_json, _) = celery.send_task.call_args.args[0], celery.send_task.call_args.kwargs["args"]
        assert task == CeleryTask.SAVE_SDK_SLEEP
        deferred = SDKSyncRequest.model_validate_json(request_json)
        assert (len(deferred.data.sleep), deferred.data.records, deferred.data.workouts) == (
            len(sample_sdk_payload["data"]["sleep"]),
            [],
            [],
        )

    def test_spans_cover_only_types_the_device_exports_itself(
        self,
        db: Session,
        import_service: ImportService,
        sample_sdk_payload: dict[str, Any],
    ) -> None:
        """A series filled from workout statistics has no export of its own on the device."""
        result = import_service.load_data(db, sample_sdk_payload, str(UserFactory().id))

        assert "weather_temperature" in result["types"]
        assert "weather_temperature" not in result["spans"]
        assert {"workouts", "sleep"} <= result["spans"].keys()

    def test_workout_statistics_are_mirrored_onto_their_workout(
        self,
        db: Session,
        import_service: ImportService,
        sample_sdk_payload: dict[str, Any],
    ) -> None:
        user = UserFactory()

        import_service.load_data(db, sample_sdk_payload, str(user.id))

        workout = db.query(EventRecord).filter(EventRecord.category == "workout").one()
        rows = {row.series_type_definition_id: row for row in db.query(EventRecordAggregate)}
        assert {row.record_id for row in rows.values()} == {workout.id}
        heart_rate = rows[get_series_type_id(SeriesType.heart_rate)]
        assert (heart_rate.min, heart_rate.avg, heart_rate.max) == (Decimal("77"), Decimal("121.49"), Decimal("141"))
        assert rows[get_series_type_id(SeriesType.weather_temperature)].avg == Decimal("11.19")
        assert rows[get_series_type_id(SeriesType.physical_effort)].avg == Decimal("1.6")
        # Active plus basal energy is the workout's total energy.
        assert rows[get_series_type_id(SeriesType.total_energy)].sum == Decimal("180.00")

    def test_a_resent_workout_keeps_its_statistics_on_the_stored_record(
        self,
        db: Session,
        import_service: ImportService,
        sample_sdk_payload: dict[str, Any],
    ) -> None:
        user = UserFactory()
        import_service.load_data(db, sample_sdk_payload, str(user.id))
        before = db.query(EventRecordAggregate).count()

        import_service.load_data(db, sample_sdk_payload, str(user.id))

        assert db.query(EventRecord).filter(EventRecord.category == "workout").count() == 1
        assert db.query(EventRecordAggregate).count() == before

    def test_a_record_spanning_minutes_keeps_its_width(
        self,
        db: Session,
        import_service: ImportService,
        sample_sdk_payload: dict[str, Any],
    ) -> None:
        user = UserFactory()
        payload = {**SDK_ENVELOPE, "data": {"records": sample_sdk_payload["data"]["records"][:1]}}

        import_service.load_data(db, payload, str(user.id))

        # 23:56:11 to 00:02:58
        assert [sample.window_seconds for sample in db.query(SeriesSample)] == [407]

    def test_import_workout_without_heart_rate(
        self,
        db: Session,
        import_service: ImportService,
    ) -> None:
        """Test importing workout without heart rate data (older devices)."""
        user = UserFactory()
        payload = {
            **SDK_ENVELOPE,
            "data": {
                "workouts": [
                    {
                        "id": "AAAA0000-1111-2222-3333-444455556666",
                        "type": "cycling",
                        "startDate": "2019-09-30T17:00:49Z",
                        "endDate": "2019-09-30T17:14:29Z",
                        "source": {
                            "name": "Apple Watch",
                            "bundleIdentifier": "com.apple.health",
                            "deviceManufacturer": "Apple Inc.",
                            "deviceModel": "Watch",
                            "productType": "Watch3,3",
                            "deviceSoftwareVersion": "5.3",
                            "operatingSystemVersion": {"majorVersion": 5, "minorVersion": 3, "patchVersion": 0},
                        },
                        "values": [
                            {"type": "duration", "unit": "s", "value": 819.51},
                            {"type": "activeEnergyBurned", "unit": "kcal", "value": 77.16},
                            {"type": "basalEnergyBurned", "unit": "kcal", "value": 19.01},
                            {"type": "indoorWorkout", "unit": "bool", "value": True},
                        ],
                    }
                ],
            },
        }

        result = import_service.load_data(db, payload, str(user.id))

        assert result["workouts_saved"] == 1

        workout = db.query(EventRecord).filter(EventRecord.category == "workout").first()
        assert workout is not None

        details = db.query(WorkoutDetails).filter(WorkoutDetails.record_id == workout.id).first()
        assert details is not None
        assert details.heart_rate_min is None
        assert details.heart_rate_max is None
        assert details.heart_rate_avg is None
        assert details.energy_burned == Decimal("96.17")  # 77.16 + 19.01

    def test_import_multiple_workouts(
        self,
        db: Session,
        import_service: ImportService,
    ) -> None:
        """Test importing multiple workouts in a single batch."""
        user = UserFactory()
        payload = {
            **SDK_ENVELOPE,
            "data": {
                "workouts": [
                    {
                        "id": "BBBB0000-1111-2222-3333-444455556666",
                        "type": "running",
                        "startDate": "2025-01-28T08:00:00Z",
                        "endDate": "2025-01-28T08:30:00Z",
                        "source": {
                            "name": "Apple Watch",
                            "bundleIdentifier": "com.apple.health",
                            "deviceManufacturer": "Apple Inc.",
                            "deviceModel": "Watch",
                            "productType": "Watch7,5",
                            "deviceSoftwareVersion": "10.0",
                            "operatingSystemVersion": {"majorVersion": 10, "minorVersion": 0, "patchVersion": 0},
                        },
                        "values": [
                            {"type": "duration", "unit": "s", "value": 1800},
                            {"type": "distance", "unit": "m", "value": 5000},
                            {"type": "averageHeartRate", "unit": "bpm", "value": 155},
                        ],
                    },
                    {
                        "id": "CCCC0000-1111-2222-3333-444455556666",
                        "type": "swimming",
                        "startDate": "2025-01-28T18:00:00Z",
                        "endDate": "2025-01-28T18:45:00Z",
                        "source": {
                            "name": "Apple Watch",
                            "bundleIdentifier": "com.apple.health",
                            "deviceManufacturer": "Apple Inc.",
                            "deviceModel": "Watch",
                            "productType": "Watch7,5",
                            "deviceSoftwareVersion": "10.0",
                            "operatingSystemVersion": {"majorVersion": 10, "minorVersion": 0, "patchVersion": 0},
                        },
                        "values": [
                            {"type": "duration", "unit": "s", "value": 2700},
                            {"type": "activeEnergyBurned", "unit": "kcal", "value": 450},
                        ],
                    },
                ],
            },
        }

        result = import_service.load_data(db, payload, str(user.id))

        assert result["workouts_saved"] == 2

        workouts = db.query(EventRecord).filter(EventRecord.category == "workout").all()
        assert len(workouts) == 2

        types = {w.type for w in workouts}
        assert types == {"running", "swimming"}

    def test_import_duplicate_workout_skipped(
        self,
        db: Session,
        import_service: ImportService,
    ) -> None:
        """Test that duplicate workouts (same datetime) are skipped."""
        user = UserFactory()
        payload: dict[str, Any] = {
            **SDK_ENVELOPE,
            "data": {
                "workouts": [
                    {
                        "id": "DDDD0000-1111-2222-3333-444455556666",
                        "type": "walking",
                        "startDate": "2025-01-29T10:00:00Z",
                        "endDate": "2025-01-29T10:30:00Z",
                        "source": {
                            "name": "Apple Watch",
                            "bundleIdentifier": "com.apple.health",
                            "deviceManufacturer": "Apple Inc.",
                            "deviceModel": "Watch",
                            "productType": "Watch7,5",
                            "deviceSoftwareVersion": "10.0",
                            "operatingSystemVersion": {"majorVersion": 10, "minorVersion": 0, "patchVersion": 0},
                        },
                        "values": [
                            {"type": "duration", "unit": "s", "value": 1800},
                        ],
                    }
                ],
            },
        }

        # First import
        result1 = import_service.load_data(db, payload, str(user.id))
        assert result1["workouts_saved"] == 1

        # Second import (same workout, different ID)
        payload["data"]["workouts"][0]["id"] = "EEEE0000-1111-2222-3333-444455556666"
        result2 = import_service.load_data(db, payload, str(user.id))

        assert result2["workouts_saved"] == 0

        workouts = db.query(EventRecord).filter(EventRecord.category == "workout").all()
        assert len(workouts) == 1

    def test_import_records_as_time_series(
        self,
        db: Session,
        import_service: ImportService,
        sample_sdk_payload: dict[str, Any],
    ) -> None:
        """Test importing HealthKit records as time series samples."""
        user = UserFactory()

        result = import_service.load_data(db, sample_sdk_payload, str(user.id))

        assert result["records_saved"] >= 0

    def test_types_written_reach_the_response(
        self,
        db: Session,
        import_service: ImportService,
        sample_sdk_payload: dict[str, Any],
    ) -> None:
        """types lists the series types the batch wrote, for absence-alerting in the logs."""
        user = UserFactory()
        payload = {**SDK_ENVELOPE, "data": {"records": sample_sdk_payload["data"]["records"]}}

        response = import_service.import_data_from_request(db, json.dumps(payload), "application/json", str(user.id))

        assert response.types == [SeriesType.steps.value]
        assert response.model_dump()["types"] == [SeriesType.steps.value]

    def test_insert_update_split_reaches_the_response(
        self,
        db: Session,
        import_service: ImportService,
        sample_sdk_payload: dict[str, Any],
    ) -> None:
        """One new + one re-sent sample must surface as 1 inserted / 1 updated.

        process_sdk_upload_task reads these off UploadDataResponse, so a value that stops
        at load_data would silently report "0 new, 0 updated" on every sync.
        """
        user = UserFactory()
        record = sample_sdk_payload["data"]["records"][0]
        second = {
            **record,
            "id": "11112222-3333-4444-5555-666677778888",
            "startDate": "2022-05-29T01:00:00Z",
            "endDate": "2022-05-29T01:05:00Z",
        }
        payload = {**SDK_ENVELOPE, "data": {"records": [record]}}

        first = import_service.import_data_from_request(db, json.dumps(payload), "application/json", str(user.id))
        assert (first.records_inserted, first.records_updated) == (1, 0)

        # re-send the first sample (upsert in place) alongside a genuinely new one
        payload["data"]["records"] = [record, second]
        again = import_service.import_data_from_request(db, json.dumps(payload), "application/json", str(user.id))

        assert again.records_saved == 2
        assert again.records_inserted == 1
        assert again.records_updated == 1
        # and it survives the model_dump() the Celery task consumes
        dumped = again.model_dump()
        assert dumped["records_inserted"] == 1
        assert dumped["records_updated"] == 1

    def test_import_empty_payload(
        self,
        db: Session,
        import_service: ImportService,
    ) -> None:
        """Test importing empty payload returns zeros."""
        user = UserFactory()
        payload: dict[str, Any] = {**SDK_ENVELOPE, "data": {}}

        result = import_service.load_data(db, payload, str(user.id))

        assert result["workouts_saved"] == 0
        assert result["records_saved"] == 0
        assert result["sleep_saved"] == 0

    def test_import_workout_with_steps(
        self,
        db: Session,
        import_service: ImportService,
    ) -> None:
        """Test workout with step count statistic."""
        user = UserFactory()
        payload = {
            **SDK_ENVELOPE,
            "data": {
                "workouts": [
                    {
                        "id": "FFFF0000-1111-2222-3333-444455556666",
                        "type": "walking",
                        "startDate": "2025-01-29T12:00:00Z",
                        "endDate": "2025-01-29T12:45:00Z",
                        "source": {
                            "name": "Apple Watch",
                            "bundleIdentifier": "com.apple.health",
                            "deviceManufacturer": "Apple Inc.",
                            "deviceModel": "Watch",
                            "productType": "Watch7,5",
                            "deviceSoftwareVersion": "10.0",
                            "operatingSystemVersion": {"majorVersion": 10, "minorVersion": 0, "patchVersion": 0},
                        },
                        "values": [
                            {"type": "duration", "unit": "s", "value": 2700},
                            {"type": "stepCount", "unit": "count", "value": 4500},
                            {"type": "distance", "unit": "m", "value": 3200},
                        ],
                    }
                ],
            },
        }

        result = import_service.load_data(db, payload, str(user.id))

        assert result["workouts_saved"] == 1

        workout = db.query(EventRecord).filter(EventRecord.category == "workout").first()
        assert workout is not None

        details = db.query(WorkoutDetails).filter(WorkoutDetails.record_id == workout.id).first()
        assert details is not None
        assert details.steps_count == 4500
        assert details.distance == Decimal("3200")

    def test_last_delivery_of_a_workout_in_one_request_keeps_its_details(
        self,
        db: Session,
        import_service: ImportService,
    ) -> None:
        user = UserFactory()

        def delivery(end: str, steps: int) -> dict[str, Any]:
            return {
                "id": "ABAB0000-1111-2222-3333-444455556666",
                "type": "walking",
                "startDate": "2025-01-29T12:00:00Z",
                "endDate": end,
                "source": {"name": "Apple Watch", "bundleIdentifier": "com.apple.health"},
                "values": [{"type": "stepCount", "unit": "count", "value": steps}],
            }

        payload = {
            **SDK_ENVELOPE,
            "data": {"workouts": [delivery("2025-01-29T12:40:00Z", 4000), delivery("2025-01-29T12:45:00Z", 4500)]},
        }

        result = import_service.load_data(db, payload, str(user.id))

        assert result["workouts_saved"] == 1
        workout = db.query(EventRecord).filter(EventRecord.category == "workout").one()
        details = db.query(WorkoutDetails).filter(WorkoutDetails.record_id == workout.id).one()
        assert details.steps_count == 4500

    def test_import_workout_with_fractional_steps(
        self,
        db: Session,
        import_service: ImportService,
    ) -> None:
        """Test workout with fractional step count from Apple SDK is truncated to int."""
        user = UserFactory()
        payload = {
            **SDK_ENVELOPE,
            "data": {
                "workouts": [
                    {
                        "id": "FFFF1111-2222-3333-4444-555566667777",
                        "type": "walking",
                        "startDate": "2025-02-10T10:00:00Z",
                        "endDate": "2025-02-10T11:00:00Z",
                        "source": {
                            "name": "Apple Watch",
                            "bundleIdentifier": "com.apple.health",
                            "deviceManufacturer": "Apple Inc.",
                            "deviceModel": "Watch",
                            "productType": "Watch7,5",
                            "deviceSoftwareVersion": "10.0",
                            "operatingSystemVersion": {"majorVersion": 10, "minorVersion": 0, "patchVersion": 0},
                        },
                        "values": [
                            {"type": "duration", "unit": "s", "value": 3600},
                            {"type": "stepCount", "unit": "count", "value": 2981.57515735105},
                            {"type": "distance", "unit": "m", "value": 2165.35},
                        ],
                    }
                ],
            },
        }

        result = import_service.load_data(db, payload, str(user.id))

        assert result["workouts_saved"] == 1

        workout = db.query(EventRecord).filter(EventRecord.category == "workout").first()
        assert workout is not None

        details = db.query(WorkoutDetails).filter(WorkoutDetails.record_id == workout.id).first()
        assert details is not None
        assert details.steps_count == 2981
        assert details.distance == Decimal("2165.35")


class TestAppleSDKImportEdgeCases:
    """Edge case tests for Apple SDK import."""

    @pytest.fixture
    def import_service(self) -> ImportService:
        return ImportService()

    def test_import_workout_with_zero_duration(
        self,
        db: Session,
        import_service: ImportService,
    ) -> None:
        """Test workout with zero/missing duration uses calculated duration."""
        user = UserFactory()
        payload = {
            **SDK_ENVELOPE,
            "data": {
                "workouts": [
                    {
                        "id": "AAAA1111-2222-3333-4444-555566667777",
                        "type": "yoga",
                        "startDate": "2025-01-29T14:00:00Z",
                        "endDate": "2025-01-29T14:30:00Z",  # 30 min = 1800 seconds
                        "source": {
                            "name": "Apple Watch",
                            "bundleIdentifier": "com.apple.health",
                            "deviceManufacturer": "Apple Inc.",
                            "deviceModel": "Watch",
                            "productType": "Watch7,5",
                            "deviceSoftwareVersion": "10.0",
                            "operatingSystemVersion": {"majorVersion": 10, "minorVersion": 0, "patchVersion": 0},
                        },
                        "values": [],
                    }
                ],
            },
        }

        result = import_service.load_data(db, payload, str(user.id))

        assert result["workouts_saved"] == 1

        workout = db.query(EventRecord).filter(EventRecord.category == "workout").first()
        assert workout is not None
        assert workout.duration_seconds == 1800

    def test_unsupported_record_types_are_counted(
        self,
        db: Session,
        import_service: ImportService,
    ) -> None:
        """Types this backend can't map (e.g. from a newer SDK) are skipped and reported by type."""
        user = UserFactory()

        def record(record_id: str, metric_type: str, value: float, unit: str) -> dict[str, Any]:
            return {
                "id": record_id,
                "type": metric_type,
                "unit": unit,
                "value": value,
                "startDate": "2025-04-10T12:00:00Z",
                "endDate": "2025-04-10T12:00:00Z",
                "source": {"name": "Test Device", "bundleIdentifier": "test"},
            }

        payload = {
            **SDK_ENVELOPE,
            "data": {
                "records": [
                    record("hr-1", "HKQuantityTypeIdentifierHeartRate", 70, "count/min"),
                    record("future-1", "HKQuantityTypeIdentifierSomeFutureMetric", 42, "ms"),
                    record("future-2", "HKQuantityTypeIdentifierSomeFutureMetric", 55, "ms"),
                ],
            },
        }

        result = import_service.load_data(db, payload, str(user.id))

        assert result["records_saved"] == 1
        assert result["unsupported_types"] == {"HKQuantityTypeIdentifierSomeFutureMetric": 2}

    def test_import_workout_null_statistics(
        self,
        db: Session,
        import_service: ImportService,
    ) -> None:
        """Test workout with null values."""
        user = UserFactory()
        payload = {
            **SDK_ENVELOPE,
            "data": {
                "workouts": [
                    {
                        "id": "BBBB1111-2222-3333-4444-555566667777",
                        "type": "other",
                        "startDate": "2025-01-29T15:00:00Z",
                        "endDate": "2025-01-29T15:20:00Z",
                        "source": {
                            "name": "Apple Watch",
                            "bundleIdentifier": "com.apple.health",
                            "deviceManufacturer": "Apple Inc.",
                            "deviceModel": "Watch",
                            "productType": "Watch7,5",
                            "deviceSoftwareVersion": "10.0",
                            "operatingSystemVersion": {"majorVersion": 10, "minorVersion": 0, "patchVersion": 0},
                        },
                        "values": None,
                    }
                ],
            },
        }

        result = import_service.load_data(db, payload, str(user.id))

        assert result["workouts_saved"] == 1

        workout = db.query(EventRecord).filter(EventRecord.category == "workout").first()
        assert workout is not None

        details = db.query(WorkoutDetails).filter(WorkoutDetails.record_id == workout.id).first()
        assert details is not None
        assert details.heart_rate_avg is None
        assert details.distance is None
        assert details.energy_burned is None

    def test_import_pool_swim_laps_as_segments(
        self,
        db: Session,
        import_service: ImportService,
    ) -> None:
        """HealthKit lap events of a pool swim are stored as `length` segments in the FIT shape."""
        user = UserFactory()
        payload = {
            **SDK_ENVELOPE,
            "data": {
                "workouts": [
                    {
                        "id": "CCCC1111-2222-3333-4444-555566667777",
                        "type": "swimming",
                        "startDate": "2026-09-01T06:00:00Z",
                        "endDate": "2026-09-01T06:05:00Z",
                        "values": [{"type": "distance", "unit": "m", "value": 100}],
                        "laps": [
                            {
                                "type": "lap",
                                "startDate": "2026-09-01T06:00:00Z",
                                "endDate": "2026-09-01T06:01:00Z",
                                "distanceM": 50,
                                "strokeStyle": "freestyle",
                                "strokeCount": 22,
                                "swolf": 82,
                            },
                            {
                                "type": "lap",
                                "startDate": "2026-09-01T06:02:00Z",
                                "endDate": "2026-09-01T06:03:15Z",
                                "distanceM": 50,
                                "metadata": {"HKSwimmingStrokeStyle": "4", "HKSWOLFScore": "93"},
                            },
                        ],
                    }
                ],
            },
        }

        result = import_service.load_data(db, payload, str(user.id))

        assert result["workouts_saved"] == 1
        workout = db.query(EventRecord).filter(EventRecord.category == "workout").one()
        details = db.query(WorkoutDetails).filter(WorkoutDetails.record_id == workout.id).one()
        assert details.segments == [
            {
                "kind": "length",
                "index": 0,
                "start_time": "2026-09-01T06:00:00+00:00",
                "elapsed_seconds": 60.0,
                "swim_stroke": "freestyle",
                "total_strokes": 22.0,
                "swolf": 82.0,
                "avg_speed": 0.83,
                "length_type": "active",
            },
            {
                "kind": "length",
                "index": 1,
                "start_time": "2026-09-01T06:02:00+00:00",
                "elapsed_seconds": 75.0,
                "swim_stroke": "breaststroke",
                "swolf": 93.0,
                "avg_speed": 0.67,
                "length_type": "active",
            },
        ]

    def test_import_workout_without_energy_statistic_leaves_calories_unset(
        self,
        db: Session,
        import_service: ImportService,
    ) -> None:
        """A session with statistics but no calories, as third-party Health Connect apps send."""
        user = UserFactory()
        payload = {
            **SDK_ENVELOPE,
            "data": {
                "workouts": [
                    {
                        "id": "CCCC1111-2222-3333-4444-555566667777",
                        "type": "running",
                        "startDate": "2025-01-29T16:00:00Z",
                        "endDate": "2025-01-29T16:30:00Z",
                        "source": {"name": "Strava", "bundleIdentifier": "com.strava.stravaride"},
                        "values": [
                            {"type": "duration", "unit": "s", "value": 1800},
                            {"type": "distance", "unit": "m", "value": 5000},
                        ],
                    }
                ],
            },
        }

        import_service.load_data(db, payload, str(user.id))

        workout = db.query(EventRecord).filter(EventRecord.category == "workout").one()
        details = db.query(WorkoutDetails).filter(WorkoutDetails.record_id == workout.id).one()
        assert details.distance == Decimal("5000")
        assert details.energy_burned is None


class TestSDKWorkoutStatisticMapping:
    """Cycling, power and pedaling stats map onto workout detail fields, with a fixed precedence."""

    @pytest.fixture
    def import_service(self) -> ImportService:
        return ImportService()

    @staticmethod
    def _ios_cycling_payload(values: list[dict[str, Any]]) -> dict[str, Any]:
        """iOS 17+ outdoor ride, statistics as built by the iOS SDK's workout mapper."""
        return {
            **SDK_ENVELOPE,
            "data": {
                "workouts": [
                    {
                        "id": "6F1C2B9E-3D4A-4E8B-9C1D-2A7B5E8F0C31",
                        "type": "cycling",
                        "startDate": "2025-04-08T16:02:11Z",
                        "endDate": "2025-04-08T17:14:40Z",
                        "source": {
                            "name": "Test Apple Watch",
                            "bundleIdentifier": "com.apple.health",
                            "deviceManufacturer": "Apple Inc.",
                            "deviceModel": "Watch",
                            "productType": "Watch7,5",
                            "deviceSoftwareVersion": "11.2",
                        },
                        "values": values,
                    }
                ]
            },
        }

    @staticmethod
    def _samsung_session_payload(values: list[dict[str, Any]]) -> dict[str, Any]:
        """Samsung Health cycling session; the Android SDK forwards every numeric ExerciseSession getter."""
        return {
            "provider": "samsung",
            "sdkVersion": "1.0.0",
            "syncTimestamp": "2025-04-10T12:00:00Z",
            "data": {
                "workouts": [
                    {
                        "id": "wrk-ride-001-s0",
                        "parentId": "wrk-ride-001",
                        "type": "cycling",
                        "startDate": "2025-04-09T06:00:00Z",
                        "endDate": "2025-04-09T07:10:00Z",
                        "zoneOffset": "+02:00",
                        "source": {
                            "appId": "com.sec.android.app.shealth",
                            "deviceId": "R9ZW30ABC12",
                            "deviceName": "Galaxy Watch7",
                            "deviceManufacturer": "Samsung",
                            "deviceModel": "SM-R960",
                            "deviceType": "watch",
                        },
                        "values": values,
                    }
                ]
            },
        }

    @staticmethod
    def _details(db: Session) -> WorkoutDetails:
        workout = db.query(EventRecord).filter(EventRecord.category == "workout").one()
        return db.query(WorkoutDetails).filter(WorkoutDetails.record_id == workout.id).one()

    def test_ios_cycling_workout_maps_power_cadence_and_speed(self, db: Session, import_service: ImportService) -> None:
        payload = self._ios_cycling_payload(
            [
                {"type": "duration", "unit": "s", "value": 4349.0},
                {"type": "activeEnergyBurned", "unit": "kcal", "value": 712.3},
                {"type": "distance", "unit": "m", "value": 34120.5},
                {"type": "averageHeartRate", "unit": "bpm", "value": 148.2},
                {"type": "averageCyclingPower", "unit": "W", "value": 182.4},
                {"type": "averageCyclingCadence", "unit": "count/min", "value": 87.6},
                {"type": "averageCyclingSpeed", "unit": "m/s", "value": 7.85},
                {"type": "elevationAscended", "unit": "m", "value": 212.0},
                {"type": "indoorWorkout", "unit": "bool", "value": 0},
            ]
        )

        result = import_service.load_data(db, payload, str(UserFactory().id))

        assert result["workouts_saved"] == 1
        details = self._details(db)
        assert details.average_watts == Decimal("182.4")
        assert details.average_cadence == Decimal("87.6")
        assert details.average_speed == Decimal("7.85")
        assert details.max_watts is None
        assert details.moving_time_seconds is None

    def test_samsung_session_maps_power_and_rpm(self, db: Session, import_service: ImportService) -> None:
        payload = self._samsung_session_payload(
            [
                {"type": "duration", "value": 4200000, "unit": "ms"},
                {"type": "calories", "value": 655.0, "unit": "kcal"},
                {"type": "distance", "value": 30215.0, "unit": "m"},
                {"type": "meanHeartRate", "value": 139.0, "unit": "bpm"},
                {"type": "meanSpeed", "value": 7.19, "unit": "m/s"},
                {"type": "maxSpeed", "value": 14.2, "unit": "m/s"},
                {"type": "meanPower", "value": 171.5, "unit": ""},
                {"type": "maxPower", "value": 612.0, "unit": ""},
                {"type": "meanRpm", "value": 84.0, "unit": ""},
                # Forwarded by the SDK but deliberately not stored yet
                {"type": "maxRpm", "value": 118.0, "unit": ""},
                {"type": "count", "value": 0, "unit": ""},
                {"type": "meanCalorieBurnRate", "value": 9.4, "unit": ""},
                {"type": "maxCalorieBurnRate", "value": 17.1, "unit": ""},
                {"type": "inclineDistance", "value": 9100.0, "unit": ""},
                {"type": "declineDistance", "value": 8700.0, "unit": ""},
            ]
        )

        result = import_service.load_data(db, payload, str(UserFactory().id))

        assert result["workouts_saved"] == 1
        details = self._details(db)
        assert details.average_watts == Decimal("171.5")
        assert details.max_watts == Decimal("612")
        assert details.average_cadence == Decimal("84")
        assert details.average_speed == Decimal("7.19")
        assert details.max_speed == Decimal("14.2")

    @pytest.mark.parametrize("reverse", [False, True])
    def test_cycling_power_beats_running_power_in_any_order(
        self, db: Session, import_service: ImportService, reverse: bool
    ) -> None:
        values = [
            {"type": "averageRunningPower", "unit": "W", "value": 240.0},
            {"type": "averageCyclingPower", "unit": "W", "value": 182.4},
        ]
        payload = self._ios_cycling_payload(values[::-1] if reverse else values)

        import_service.load_data(db, payload, str(UserFactory().id))

        assert self._details(db).average_watts == Decimal("182.4")

    @pytest.mark.parametrize("reverse", [False, True])
    def test_workout_average_speed_beats_sensor_speeds_in_any_order(
        self, db: Session, import_service: ImportService, reverse: bool
    ) -> None:
        values = [
            {"type": "averageRunningSpeed", "unit": "m/s", "value": 3.1},
            {"type": "averageCyclingSpeed", "unit": "m/s", "value": 7.85},
            {"type": "averageSpeed", "unit": "m/s", "value": 7.4},
        ]
        payload = self._ios_cycling_payload(values[::-1] if reverse else values)

        import_service.load_data(db, payload, str(UserFactory().id))

        assert self._details(db).average_speed == Decimal("7.4")

    @pytest.mark.parametrize("reverse", [False, True])
    def test_cycling_speed_beats_running_speed_in_any_order(
        self, db: Session, import_service: ImportService, reverse: bool
    ) -> None:
        values = [
            {"type": "averageRunningSpeed", "unit": "m/s", "value": 3.1},
            {"type": "averageCyclingSpeed", "unit": "m/s", "value": 7.85},
        ]
        payload = self._ios_cycling_payload(values[::-1] if reverse else values)

        import_service.load_data(db, payload, str(UserFactory().id))

        assert self._details(db).average_speed == Decimal("7.85")


class TestSDKImportUnitConversion:
    """Unit conversions applied in `_build_statistic_bundles`.

    Apple HealthKit reports `body_fat_percentage` via `HKUnit.percent()` as a 0..1 ratio,
    while Android Health Connect's `BodyFatRecord.percentage` is already in percent.
    Height in meters is consistent across both platforms and must always be converted to cm.
    """

    @pytest.fixture
    def import_service(self) -> ImportService:
        return ImportService()

    @staticmethod
    def _record(metric_type: str, value: float, unit: str | None = "") -> dict[str, Any]:
        return {
            "id": f"test-{metric_type}",
            "type": metric_type,
            "unit": unit,
            "value": value,
            "startDate": "2025-04-10T12:00:00Z",
            "endDate": "2025-04-10T12:00:00Z",
            "source": {
                "name": "Test Device",
                "bundleIdentifier": "test",
            },
        }

    def _build_request(self, provider: str, records: list[dict[str, Any]]) -> SDKSyncRequest:
        return SDKSyncRequest(
            **{
                "provider": provider,
                "sdkVersion": "1.0.0",
                "syncTimestamp": "2025-04-10T12:00:00Z",
                "data": {"records": records},
            }
        )

    def test_apple_body_fat_percentage_scaled_by_100(
        self,
        import_service: ImportService,
    ) -> None:
        """Apple sends ratio 0.304 — must be stored as 30.4 (%)."""
        user_id = str(uuid4())
        request = self._build_request(
            "apple",
            [self._record("HKQuantityTypeIdentifierBodyFatPercentage", 0.304)],
        )
        samples = import_service._build_statistic_bundles(request.data.records, request.provider, user_id)

        assert len(samples) == 1
        assert samples[0].series_type == SeriesType.body_fat_percentage
        assert samples[0].value == Decimal("30.400")

    def test_apple_hrv_sdnn_and_rmssd_map_to_separate_series(
        self,
        import_service: ImportService,
    ) -> None:
        """iOS 27 adds RMSSD next to SDNN - each must land in its own series, in ms."""
        user_id = str(uuid4())
        request = self._build_request(
            "apple",
            [
                self._record("HKQuantityTypeIdentifierHeartRateVariabilitySDNN", 48.2, unit="ms"),
                self._record("HKQuantityTypeIdentifierHeartRateVariabilityRMSSD", 36.7, unit="ms"),
            ],
        )
        samples = import_service._build_statistic_bundles(request.data.records, request.provider, user_id)

        values = {sample.series_type: sample.value for sample in samples}
        assert values == {
            SeriesType.heart_rate_variability_sdnn: Decimal("48.200"),
            SeriesType.heart_rate_variability_rmssd: Decimal("36.700"),
        }

    def test_apple_wrist_temperature_maps_to_skin_temperature(
        self,
        import_service: ImportService,
    ) -> None:
        """Apple Watch's overnight wrist reading is skin temperature - keep it out of the thermometer series."""
        user_id = str(uuid4())
        request = self._build_request(
            "apple",
            [
                self._record("HKQuantityTypeIdentifierBodyTemperature", 36.6, unit="degC"),
                self._record("HKQuantityTypeIdentifierAppleSleepingWristTemperature", 34.8, unit="degC"),
            ],
        )
        samples = import_service._build_statistic_bundles(request.data.records, request.provider, user_id)

        values = {sample.series_type: sample.value for sample in samples}
        assert values == {
            SeriesType.body_temperature: Decimal("36.600"),
            SeriesType.skin_temperature: Decimal("34.800"),
        }

    def test_health_connect_body_fat_percentage_not_scaled(
        self,
        import_service: ImportService,
    ) -> None:
        """Health Connect sends already-percent 30.4 — must be stored as 30.4 (no x100)."""
        user_id = str(uuid4())
        request = self._build_request(
            "health_connect",
            [self._record("BODY_FAT", 30.4)],
        )
        samples = import_service._build_statistic_bundles(request.data.records, request.provider, user_id)

        assert len(samples) == 1
        assert samples[0].series_type == SeriesType.body_fat_percentage
        assert samples[0].value == Decimal("30.4")

    def test_samsung_body_fat_percentage_not_scaled(
        self,
        import_service: ImportService,
    ) -> None:
        """Samsung uses Health Connect semantics — already percent, must not be scaled."""
        user_id = str(uuid4())
        request = self._build_request(
            "samsung",
            [self._record("BODY_FAT", 18.5)],
        )
        samples = import_service._build_statistic_bundles(request.data.records, request.provider, user_id)

        assert len(samples) == 1
        assert samples[0].series_type == SeriesType.body_fat_percentage
        assert samples[0].value == Decimal("18.5")

    def test_apple_height_converted_meters_to_centimeters(
        self,
        import_service: ImportService,
    ) -> None:
        """Height in meters 1.7526 — must be stored as 175.26 cm regardless of provider."""
        user_id = str(uuid4())
        request = self._build_request(
            "apple",
            [self._record("HKQuantityTypeIdentifierHeight", 1.7526)],
        )
        samples = import_service._build_statistic_bundles(request.data.records, request.provider, user_id)

        assert len(samples) == 1
        assert samples[0].series_type == SeriesType.height
        assert samples[0].value == Decimal("175.2600")

    def test_health_connect_height_converted_meters_to_centimeters(
        self,
        import_service: ImportService,
    ) -> None:
        """Health Connect also sends height in meters — the x100 conversion still applies."""
        user_id = str(uuid4())
        request = self._build_request(
            "health_connect",
            [self._record("HEIGHT", 1.7526)],
        )
        samples = import_service._build_statistic_bundles(request.data.records, request.provider, user_id)

        assert len(samples) == 1
        assert samples[0].series_type == SeriesType.height
        assert samples[0].value == Decimal("175.2600")

    @pytest.mark.parametrize("metric_type", ["ACTIVITY_INTENSITY_MODERATE", "ACTIVITY_INTENSITY_VIGOROUS"])
    def test_health_connect_activity_intensity_minutes_are_exercise_time(
        self,
        import_service: ImportService,
        metric_type: str,
    ) -> None:
        """Moderate and vigorous minutes are both exercise_time, taken from the record's length, not its value."""
        record = self._record(metric_type, 999, unit="s") | {
            "startDate": "2025-04-10T10:00:00Z",
            "endDate": "2025-04-10T10:25:00Z",
        }
        request = self._build_request("health_connect", [record])
        samples = import_service._build_statistic_bundles(request.data.records, request.provider, str(uuid4()))

        assert len(samples) == 1
        assert samples[0].series_type == SeriesType.exercise_time
        assert samples[0].value == Decimal("25")

    @pytest.mark.parametrize("end", ["2025-04-10T09:35:00Z", "2025-04-10T10:00:00Z"])
    def test_health_connect_activity_intensity_without_minutes_is_dropped(self, end: str) -> None:
        """A reversed or empty interval holds no minutes; the import reports it as dropped."""
        intensity = self._record("ACTIVITY_INTENSITY_MODERATE", 999, unit="s") | {
            "startDate": "2025-04-10T10:00:00Z",
            "endDate": end,
        }
        raw = {
            "provider": "health_connect",
            "sdkVersion": "1.0.0",
            "syncTimestamp": "2025-04-10T12:00:00Z",
            "data": {"records": [intensity, self._record("STEPS", 100)]},
        }

        request, dropped = _parse_sync_request(raw)

        assert [record.type for record in request.data.records] == ["STEPS"]
        assert [(record["collection"], record["index"]) for record in dropped] == [("records", 0)]

    def test_health_connect_moderate_and_vigorous_with_one_start_keep_one_sample(
        self, db: Session, import_service: ImportService
    ) -> None:
        """Both intensities are exercise_time, so the later record from one source with the same start overwrites."""
        user = UserFactory()
        moderate = self._record("ACTIVITY_INTENSITY_MODERATE", 0) | {
            "id": "moderate",
            "startDate": "2025-04-10T10:00:00Z",
            "endDate": "2025-04-10T10:30:00Z",
        }
        vigorous = self._record("ACTIVITY_INTENSITY_VIGOROUS", 0) | {
            "id": "vigorous",
            "startDate": "2025-04-10T10:00:00Z",
            "endDate": "2025-04-10T10:10:00Z",
        }
        payload = {**SDK_ENVELOPE, "provider": "health_connect", "data": {"records": [moderate, vigorous]}}

        import_service.import_data_from_request(db, json.dumps(payload), "application/json", str(user.id))

        stored = db.query(SeriesSample).join(DataSource).filter(DataSource.user_id == user.id).one()
        assert stored.series_type_definition_id == get_series_type_id(SeriesType.exercise_time)
        assert stored.value == Decimal("10")  # the vigorous one

    @pytest.mark.parametrize(
        ("unit", "expected"),
        [
            ("cal", Decimal("450")),
            ("Cal", Decimal("450000")),
            ("kcal", Decimal("450000")),
            (None, Decimal("450000")),
        ],
    )
    def test_dietary_energy_small_calories_converted_to_kcal(
        self,
        import_service: ImportService,
        unit: str | None,
        expected: Decimal,
    ) -> None:
        """Dietary energy is stored in kcal; only a small-calorie ("cal") unit is divided by 1000."""
        request = self._build_request(
            "health_connect",
            [self._record("DIETARY_ENERGY", 450000, unit=unit)],
        )
        samples = import_service._build_statistic_bundles(request.data.records, request.provider, str(uuid4()))

        assert len(samples) == 1
        assert samples[0].series_type == SeriesType.dietary_energy_consumed
        assert samples[0].value == expected

    @pytest.mark.parametrize(
        ("unit", "expected"),
        [
            ("mmol/L", Decimal("110.1092202")),
            ("MMOL/L", Decimal("110.1092202")),
            (None, Decimal("6.111")),
            ("", Decimal("6.111")),
        ],
    )
    def test_health_connect_blood_glucose_unit_handling(
        self,
        import_service: ImportService,
        unit: str | None,
        expected: Decimal,
    ) -> None:
        """Health Connect glucose arrives in mmol/L and must be stored as mg/dL; only a mmol unit converts."""
        user_id = str(uuid4())
        request = self._build_request(
            "samsung",
            [self._record("BLOOD_GLUCOSE", 6.111, unit=unit)],
        )
        samples = import_service._build_statistic_bundles(request.data.records, request.provider, user_id)

        assert len(samples) == 1
        assert samples[0].series_type == SeriesType.blood_glucose
        assert samples[0].value == expected

    def test_healthkit_blood_glucose_not_scaled(
        self,
        import_service: ImportService,
    ) -> None:
        """HealthKit reports glucose in mg/dL - stored unchanged."""
        user_id = str(uuid4())
        request = self._build_request(
            "apple",
            [self._record("HKQuantityTypeIdentifierBloodGlucose", 105, unit="mg/dL")],
        )
        samples = import_service._build_statistic_bundles(request.data.records, request.provider, user_id)

        assert len(samples) == 1
        assert samples[0].series_type == SeriesType.blood_glucose
        assert samples[0].value == Decimal("105")

    def test_apple_hip_circumference_maps_to_own_series(
        self,
        import_service: ImportService,
    ) -> None:
        """iOS 27.3 adds HKQuantityTypeIdentifierHipCircumference beside waist; cm is stored unchanged."""
        request = self._build_request(
            "apple",
            [self._record("HKQuantityTypeIdentifierHipCircumference", 98.0, unit="cm")],
        )
        samples = import_service._build_statistic_bundles(request.data.records, request.provider, str(uuid4()))

        assert len(samples) == 1
        assert samples[0].series_type == SeriesType.hip_circumference
        assert samples[0].value == Decimal("98.000")


class TestSDKImportPercentageScale:
    """Percentage metrics: iOS SDK builds before `APPLE_SDK_PERCENT_SCALE_MIN_VERSION` send a
    0-1 fraction labelled "%", newer builds send 0-100 like Health Connect does. Unknown versions
    keep the legacy x100, so old app builds stay correct.
    """

    BODY_FAT = "HKQuantityTypeIdentifierBodyFatPercentage"
    WALKING_TYPES = (
        ("HKQuantityTypeIdentifierWalkingDoubleSupportPercentage", SeriesType.walking_double_support_percentage),
        ("HKQuantityTypeIdentifierWalkingAsymmetryPercentage", SeriesType.walking_asymmetry_percentage),
        ("HKQuantityTypeIdentifierAppleWalkingSteadiness", SeriesType.walking_steadiness),
    )

    @pytest.fixture
    def import_service(self) -> ImportService:
        return ImportService()

    @staticmethod
    def _record(metric_type: str, value: float) -> dict[str, Any]:
        return {
            "id": f"test-{metric_type}",
            "type": metric_type,
            "unit": "%",
            "value": value,
            "startDate": "2025-04-10T12:00:00Z",
            "endDate": "2025-04-10T12:00:00Z",
            "source": {"name": "Test Device", "bundleIdentifier": "test"},
        }

    def _samples(
        self, import_service: ImportService, provider: str, sdk_version: str | None, records: list[dict[str, Any]]
    ) -> dict[SeriesType, Decimal]:
        request = SDKSyncRequest(
            provider=provider,
            sdkVersion=sdk_version or "",
            syncTimestamp="2025-04-10T12:00:00Z",
            data={"records": records},
        )
        samples = import_service._build_statistic_bundles(
            request.data.records, request.provider, str(uuid4()), sdk_version
        )
        return {sample.series_type: sample.value for sample in samples}

    @pytest.mark.parametrize(
        "sdk_version",
        [
            "0.14.0",
            "0.16.0",
            "0.1.0",  # reported by iOS SDK 0.3.0 / 0.4.0
            "0.13.0",  # reported by iOS SDK 0.14.0
            None,
            "",
            "n/a",
            "not-a-version",
        ],
    )
    def test_old_or_unknown_apple_sdk_scales_fraction(
        self, import_service: ImportService, sdk_version: str | None
    ) -> None:
        values = self._samples(
            import_service,
            "apple",
            sdk_version,
            [self._record(self.BODY_FAT, 0.304)] + [self._record(t, 0.12) for t, _ in self.WALKING_TYPES],
        )

        assert values[SeriesType.body_fat_percentage] == Decimal("30.400")
        for _, series_type in self.WALKING_TYPES:
            assert values[series_type] == Decimal("12.00")

    @pytest.mark.parametrize("sdk_version", ["0.17.0", "0.17.0-beta.1", "0.18.2", "1.0.0"])
    def test_new_apple_sdk_value_kept_as_is(self, import_service: ImportService, sdk_version: str) -> None:
        values = self._samples(
            import_service,
            "apple",
            sdk_version,
            [self._record(self.BODY_FAT, 30.4)] + [self._record(t, 12) for t, _ in self.WALKING_TYPES],
        )

        assert values[SeriesType.body_fat_percentage] == Decimal("30.4")
        for _, series_type in self.WALKING_TYPES:
            assert values[series_type] == Decimal("12")

    @pytest.mark.parametrize("provider", ["health_connect", "samsung"])
    @pytest.mark.parametrize("sdk_version", ["0.1.0", "1.0.0", None])
    def test_android_body_fat_never_scaled(
        self, import_service: ImportService, provider: str, sdk_version: str | None
    ) -> None:
        values = self._samples(import_service, provider, sdk_version, [self._record("BODY_FAT", 30.4)])

        assert values[SeriesType.body_fat_percentage] == Decimal("30.4")

    @pytest.mark.parametrize(
        ("sdk_version", "sent", "expected"),
        [("0.16.0", 0.304, Decimal("30.400")), ("0.17.0", 30.4, Decimal("30.400"))],
    )
    def test_sdk_version_from_envelope_reaches_stored_value(
        self, db: Session, import_service: ImportService, sdk_version: str, sent: float, expected: Decimal
    ) -> None:
        user = UserFactory()
        payload = {**SDK_ENVELOPE, "sdkVersion": sdk_version, "data": {"records": [self._record(self.BODY_FAT, sent)]}}

        import_service.import_data_from_request(db, json.dumps(payload), "application/json", str(user.id))

        stored = db.query(SeriesSample).join(DataSource).filter(DataSource.user_id == user.id).one()
        assert stored.value == expected


class TestSDKImportNutrition:
    """Dietary/nutrition metric types map to per-nutrient SeriesType samples."""

    @pytest.fixture
    def import_service(self) -> ImportService:
        return ImportService()

    @staticmethod
    def _build_record(metric_type: str, value: float, unit: str) -> dict[str, Any]:
        return {
            "id": f"test-{metric_type}",
            "type": metric_type,
            "unit": unit,
            "value": value,
            "startDate": "2025-04-10T12:00:00Z",
            "endDate": "2025-04-10T12:00:00Z",
            "source": {
                "name": "Test Device",
                "bundleIdentifier": "test",
            },
        }

    def _build_request(self, provider: str, records: list[dict[str, Any]]) -> SDKSyncRequest:
        return SDKSyncRequest(
            **{
                "provider": provider,
                "sdkVersion": "1.0.0",
                "syncTimestamp": "2025-04-10T12:00:00Z",
                "data": {"records": records},
            }
        )

    def test_dietary_protein_maps_to_series_type(self, import_service: ImportService) -> None:
        user_id = str(uuid4())
        request = self._build_request(
            "apple",
            [self._build_record("HKQuantityTypeIdentifierDietaryProtein", value=24.5, unit="g")],
        )
        samples = import_service._build_statistic_bundles(request.data.records, request.provider, user_id)

        assert len(samples) == 1
        assert samples[0].series_type == SeriesType.dietary_protein
        assert samples[0].value == Decimal("24.5")

    def test_dietary_water_liters_converted_to_hydration_milliliters(self, import_service: ImportService) -> None:
        """HealthKit reports dietary water in liters; the unified hydration series is in mL."""
        user_id = str(uuid4())
        request = self._build_request(
            "apple",
            [self._build_record("HKQuantityTypeIdentifierDietaryWater", value=0.5, unit="L")],
        )
        samples = import_service._build_statistic_bundles(request.data.records, request.provider, user_id)

        assert len(samples) == 1
        assert samples[0].series_type == SeriesType.hydration
        assert samples[0].value == Decimal("500.0")

    def test_hydration_reported_in_milliliters_is_not_rescaled(self, import_service: ImportService) -> None:
        """A provider that already reports hydration in mL (e.g. Google Health API) is untouched."""
        user_id = str(uuid4())
        request = self._build_request(
            "google",
            [self._build_record("HYDRATION", value=500, unit="mL")],
        )
        samples = import_service._build_statistic_bundles(request.data.records, request.provider, user_id)

        assert len(samples) == 1
        assert samples[0].series_type == SeriesType.hydration
        assert samples[0].value == Decimal("500")

    def test_hydration_with_unrelated_unit_starting_with_l_is_not_rescaled(self, import_service: ImportService) -> None:
        """A bogus/unexpected unit like "lb" must not be mistaken for a liter alias."""
        user_id = str(uuid4())
        request = self._build_request(
            "apple",
            [self._build_record("HKQuantityTypeIdentifierDietaryWater", value=500, unit="lb")],
        )
        samples = import_service._build_statistic_bundles(request.data.records, request.provider, user_id)

        assert len(samples) == 1
        assert samples[0].series_type == SeriesType.hydration
        assert samples[0].value == Decimal("500")


class TestSDKImportMealCorrelation:
    """HealthKit HKCorrelationType.food records arrive mixed into `records[]` and
    group sibling nutrient samples via their shared `parentId`."""

    @pytest.fixture
    def import_service(self) -> ImportService:
        return ImportService()

    @staticmethod
    def _correlation_record(correlation_id: str, end_date: str = "2026-09-18T12:00:00Z") -> dict[str, Any]:
        return {
            "id": correlation_id,
            "type": "HKCorrelationTypeIdentifierFood",
            "startDate": "2026-09-18T12:00:00Z",
            "endDate": end_date,
            "zoneOffset": "+02:00",
            "source": {"name": "MyFitnessPal", "bundleIdentifier": "com.myfitnesspal.mfp"},
            "metadata": {"title": "Kurczak z ryżem", "mealType": "obiad"},
            "value": 1,
            "unit": None,
        }

    @staticmethod
    def _nutrient_record(
        external_id: str, metric_type: str, value: float, unit: str, parent_id: str | None
    ) -> dict[str, Any]:
        return {
            "id": external_id,
            "parentId": parent_id,
            "type": metric_type,
            "value": value,
            "unit": unit,
            "startDate": "2026-09-18T12:00:00Z",
            "endDate": "2026-09-18T12:00:00Z",
            "source": {"name": "MyFitnessPal", "bundleIdentifier": "com.myfitnesspal.mfp"},
        }

    def _build_payload(self, records: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "provider": "apple",
            "sdkVersion": "1.2.0",
            "syncTimestamp": "2026-09-18T12:00:00Z",
            "data": {"records": records},
        }

    def _user_samples(self, db: Session, user_id: UUID) -> list[SeriesSample]:
        return db.query(SeriesSample).join(DataSource).filter(DataSource.user_id == user_id).all()

    def test_food_correlation_creates_meal_with_its_nutrients(self, db: Session, import_service: ImportService) -> None:
        """The correlation's nutrient records are stored on the meal, not as samples; a record
        without parentId (caffeine) stays a loose sample and is not part of the meal."""
        user = UserFactory()
        payload = self._build_payload(
            [
                self._correlation_record("MEAL-1"),
                self._nutrient_record(
                    "energy-1", "HKQuantityTypeIdentifierDietaryEnergyConsumed", 550, "Cal", "MEAL-1"
                ),
                self._nutrient_record("protein-1", "HKQuantityTypeIdentifierDietaryProtein", 38.2, "g", "MEAL-1"),
                self._nutrient_record("caffeine-1", "HKQuantityTypeIdentifierDietaryCaffeine", 95, "mg", None),
            ]
        )

        result = import_service.load_data(db, payload, str(user.id))

        assert result["meals_saved"] == 1
        meal = db.query(EventRecord).filter(EventRecord.category == "meal").one()
        assert meal.external_id == "MEAL-1"
        detail = db.query(MealDetails).filter(MealDetails.record_id == meal.id).one()
        assert detail.title == "Kurczak z ryżem"
        assert detail.meal_type == "obiad"
        assert detail.nutrients == {"dietary_energy_consumed": 550.0, "dietary_protein": 38.2}

        assert [s.value for s in self._user_samples(db, user.id)] == [Decimal("95")]

        meals = event_record_service.get_meals(db, user.id, EventRecordQueryParams()).data
        assert meals[0].calories_kcal == 550.0
        assert meals[0].macros is not None
        assert meals[0].macros.protein_g == 38.2
        assert "dietary_caffeine" not in meals[0].nutrients

    def test_meal_created_fires_once_for_a_new_meal_with_its_nutrients(
        self, db: Session, import_service: ImportService
    ) -> None:
        user = UserFactory()
        payload = self._build_payload(
            [
                self._correlation_record("MEAL-1"),
                self._nutrient_record(
                    "energy-1", "HKQuantityTypeIdentifierDietaryEnergyConsumed", 550, "Cal", "MEAL-1"
                ),
            ]
        )

        with (
            patch("app.services.event_record_service.svix_service.is_enabled", autospec=True, return_value=True),
            patch("app.services.event_record_service.on_meal_created", autospec=True) as on_meal_created,
        ):
            import_service.load_data(db, payload, str(user.id))
            import_service.load_data(db, payload, str(user.id))

        on_meal_created.assert_called_once()
        assert on_meal_created.call_args.kwargs["title"] == "Kurczak z ryżem"
        assert on_meal_created.call_args.kwargs["calories_kcal"] == 550.0

    def test_meals_sharing_the_same_interval_are_all_saved(self, db: Session, import_service: ImportService) -> None:
        """MyFitnessPal logs every meal of a day with the same interval. Each meal is its own
        record with its own nutrients, and the rest of the batch (a workout) is unaffected."""
        user = UserFactory()
        payload = self._build_payload(
            [
                {**self._correlation_record("MEAL-1"), "metadata": {"mealType": "breakfast"}},
                {**self._correlation_record("MEAL-2"), "metadata": {"mealType": "lunch"}},
                self._nutrient_record("protein-1", "HKQuantityTypeIdentifierDietaryProtein", 6, "g", "MEAL-1"),
                self._nutrient_record("protein-2", "HKQuantityTypeIdentifierDietaryProtein", 40.42, "g", "MEAL-2"),
            ]
        )
        payload["data"]["workouts"] = [
            {
                "id": "WORKOUT-1",
                "type": "walking",
                "startDate": "2026-09-18T09:00:00Z",
                "endDate": "2026-09-18T09:30:00Z",
                "source": {"name": "Test Apple Watch", "bundleIdentifier": "com.apple.health"},
            }
        ]

        result = import_service.load_data(db, payload, str(user.id))

        assert result["meals_saved"] == 2
        assert result["workouts_saved"] == 1
        meals = event_record_service.get_meals(db, user.id, EventRecordQueryParams()).data
        assert {m.meal_type: m.nutrients["dietary_protein"].value for m in meals} == {
            "breakfast": 6.0,
            "lunch": 40.42,
        }
        assert self._user_samples(db, user.id) == []

    def test_meal_replay_joins_the_legacy_source_keyed_by_the_relaying_iphone(
        self, db: Session, import_service: ImportService
    ) -> None:
        """Older iOS SDKs stored meals under the relaying iPhone's model; once the model is dropped at
        ingest, the meal's app id re-keys that legacy source instead of storing the meal again."""
        user = UserFactory()
        legacy = DataSourceFactory(
            user=user, provider=ProviderName.APPLE, device_model="iPhone16,1", source="MyFitnessPal"
        )
        EventRecordFactory(
            data_source=legacy, category="meal", type="HKCorrelationTypeIdentifierFood", external_id="MEAL-1"
        )
        record = self._correlation_record("MEAL-1")
        record["source"] = {**record["source"], "deviceModel": "iPhone16,1"}

        import_service.load_data(db, self._build_payload([record]), str(user.id))
        db.expire_all()

        meal = db.query(EventRecord).filter(EventRecord.category == "meal").one()
        assert meal.data_source_id == legacy.id
        stamped = db.get(DataSource, legacy.id)
        assert stamped.source_app_id == "com.myfitnesspal.mfp"
        assert stamped.device_model is None

    def test_food_correlation_resync_updates_the_meal_in_place(
        self, db: Session, import_service: ImportService
    ) -> None:
        """A meal's window shifts as items are added to it; the external_id keeps it the same
        meal, and its nutrients are replaced by the latest set."""
        user = UserFactory()
        first_batch = self._build_payload(
            [
                self._correlation_record("MEAL-1"),
                self._nutrient_record(
                    "energy-1", "HKQuantityTypeIdentifierDietaryEnergyConsumed", 550, "Cal", "MEAL-1"
                ),
                self._nutrient_record("sugar-1", "HKQuantityTypeIdentifierDietarySugar", 10, "g", "MEAL-1"),
            ]
        )
        second_batch = self._build_payload(
            [
                {
                    **self._correlation_record("MEAL-1", end_date="2026-09-18T12:15:00Z"),
                    "startDate": "2026-09-18T11:45:00Z",
                },
                self._nutrient_record(
                    "energy-1", "HKQuantityTypeIdentifierDietaryEnergyConsumed", 600, "Cal", "MEAL-1"
                ),
            ]
        )

        first = import_service.load_data(db, first_batch, str(user.id))
        second = import_service.load_data(db, second_batch, str(user.id))

        assert first["meals_saved"] == 1
        assert second["meals_saved"] == 0
        meal = db.query(EventRecord).filter(EventRecord.category == "meal").one()
        db.refresh(meal)
        assert meal.start_datetime.isoformat() == "2026-09-18T11:45:00+00:00"
        assert meal.end_datetime.isoformat() == "2026-09-18T12:15:00+00:00"
        detail = db.query(MealDetails).filter(MealDetails.record_id == meal.id).one()
        db.refresh(detail)
        assert detail.nutrients == {"dietary_energy_consumed": 600.0}

    def test_nutrient_record_without_its_correlation_in_the_batch_stays_loose(
        self, db: Session, import_service: ImportService
    ) -> None:
        user = UserFactory()
        payload = self._build_payload(
            [
                self._nutrient_record(
                    "energy-1", "HKQuantityTypeIdentifierDietaryEnergyConsumed", 550, "Cal", "MEAL-1"
                ),
            ]
        )

        result = import_service.load_data(db, payload, str(user.id))

        assert result["meals_saved"] == 0
        assert [s.value for s in self._user_samples(db, user.id)] == [Decimal("550")]

    def test_non_nutrient_record_with_meal_parent_id_stays_loose(
        self, db: Session, import_service: ImportService
    ) -> None:
        user = UserFactory()
        payload = self._build_payload(
            [
                self._correlation_record("MEAL-1"),
                self._nutrient_record("hr-1", "HKQuantityTypeIdentifierHeartRate", 70, "count/min", "MEAL-1"),
            ]
        )

        import_service.load_data(db, payload, str(user.id))

        assert db.query(MealDetails).one().nutrients == {}
        assert [s.value for s in self._user_samples(db, user.id)] == [Decimal("70")]


class TestSDKImportSameInstantEntries:
    """Loose food and water items logged at one instant (two meals at 12:00) are entries of their own, kept apart by
    their ids; any other series still keeps one value per instant."""

    ENERGY = "HKQuantityTypeIdentifierDietaryEnergyConsumed"
    PROTEIN = "HKQuantityTypeIdentifierDietaryProtein"

    @pytest.fixture
    def import_service(self) -> ImportService:
        return ImportService()

    @staticmethod
    def _load(db: Session, import_service: ImportService, user_id: UUID, records: list[dict[str, Any]]) -> Any:
        payload = {
            "provider": "apple",
            "sdkVersion": "1.2.0",
            "syncTimestamp": "2026-09-18T12:00:00Z",
            "data": {"records": records},
        }
        return import_service.load_data(db, payload, str(user_id))

    @staticmethod
    def _values(db: Session, user_id: UUID) -> dict[str, list[float]]:
        """Stored values per series, for one user, smallest first."""
        values: dict[str, list[float]] = {}
        for sample in db.query(SeriesSample).join(DataSource).filter(DataSource.user_id == user_id):
            series = get_series_type_from_id(sample.series_type_definition_id).value
            values.setdefault(series, []).append(float(sample.value))
        return {series: sorted(found) for series, found in values.items()}

    @staticmethod
    def _loose(record_id: str | None, metric_type: str, value: float, unit: str) -> dict[str, Any]:
        """A record with no parentId, all at the same instant from the same app."""
        return {
            "id": record_id,
            "type": metric_type,
            "value": value,
            "unit": unit,
            "startDate": "2026-09-18T12:00:00Z",
            "endDate": "2026-09-18T12:00:00Z",
            "source": {"name": "MyFitnessPal", "bundleIdentifier": "com.myfitnesspal.mfp"},
        }

    def _meals(self) -> list[dict[str, Any]]:
        return [
            self._loose("breakfast-kcal", self.ENERGY, 520, "Cal"),
            self._loose("lunch-kcal", self.ENERGY, 610, "Cal"),
            self._loose("snack-kcal", self.ENERGY, 180, "Cal"),
            self._loose("dinner-kcal", self.ENERGY, 700, "Cal"),
        ]

    def test_items_logged_at_one_instant_are_each_stored(self, db: Session, import_service: ImportService) -> None:
        user = UserFactory()
        self._load(
            db,
            import_service,
            user.id,
            [
                self._loose("breakfast-kcal", self.ENERGY, 520, "Cal"),
                self._loose("lunch-kcal", self.ENERGY, 610, "Cal"),
                self._loose("breakfast-protein", self.PROTEIN, 30, "g"),
                self._loose("lunch-protein", self.PROTEIN, 42, "g"),
            ],
        )

        assert self._values(db, user.id) == {"dietary_energy_consumed": [520.0, 610.0], "dietary_protein": [30.0, 42.0]}

    def test_each_day_rolls_up_its_own_items_at_an_instant_two_days_share(
        self, db: Session, import_service: ImportService
    ) -> None:
        """23:30 UTC is still the 18th at +00:00 and already the 19th at +01:00."""
        user = UserFactory()
        late = {"startDate": "2026-09-18T23:30:00Z", "endDate": "2026-09-18T23:30:00Z"}
        self._load(
            db,
            import_service,
            user.id,
            [
                {**self._loose("a-kcal", self.ENERGY, 100, "Cal"), **late, "zoneOffset": "+00:00"},
                {**self._loose("b-kcal", self.ENERGY, 200, "Cal"), **late, "zoneOffset": "+01:00"},
            ],
        )
        source_id = db.query(DataSource.id).filter(DataSource.user_id == user.id).scalar()

        SeriesRollupRepository().roll_up(db, source_id, [date(2026, 9, 18), date(2026, 9, 19)])

        days = db.query(SeriesAggregate).filter(SeriesAggregate.data_source_id == source_id)
        # Each day starts at its local midnight: the 18th at 00:00 UTC, the 19th at 23:00 UTC the day before
        assert sorted((d.period_start, float(d.sum), float(d.last), d.zone_offset) for d in days) == [
            (datetime(2026, 9, 18, 0, tzinfo=UTC), 100.0, 100.0, "+00:00"),
            (datetime(2026, 9, 18, 23, tzinfo=UTC), 200.0, 200.0, "+01:00"),
        ]

    def test_a_batch_sent_again_changes_nothing(self, db: Session, import_service: ImportService) -> None:
        user = UserFactory()
        records = [*self._meals(), self._loose("breakfast-kcal", self.ENERGY, 520, "Cal")]
        self._load(db, import_service, user.id, records)

        again = self._load(db, import_service, user.id, list(reversed(records)))

        assert self._values(db, user.id) == {"dietary_energy_consumed": [180.0, 520.0, 610.0, 700.0]}
        assert again["records_inserted"] == 0

    def test_an_item_sent_in_a_later_batch_is_added(self, db: Session, import_service: ImportService) -> None:
        user = UserFactory()
        self._load(db, import_service, user.id, self._meals()[:2])

        later = self._load(db, import_service, user.id, [self._loose("dessert-kcal", self.ENERGY, 200, "Cal")])

        assert self._values(db, user.id) == {"dietary_energy_consumed": [200.0, 520.0, 610.0]}
        assert later["records_inserted"] == 1

    def test_a_row_stored_without_a_key_is_replaced_by_the_keyed_items_of_its_instant(
        self, db: Session, import_service: ImportService
    ) -> None:
        """Nothing tells which item a row stored before entry keys holds, so a re-sync replaces it."""
        user = UserFactory()
        self._load(db, import_service, user.id, self._meals()[:1])
        db.query(SeriesSample).update({SeriesSample.entry_key: ""})

        self._load(db, import_service, user.id, self._meals()[:2])

        assert self._values(db, user.id) == {"dietary_energy_consumed": [520.0, 610.0]}

    def test_a_row_stored_without_a_key_stays_when_no_keyed_item_reaches_its_instant(
        self, db: Session, import_service: ImportService
    ) -> None:
        user = UserFactory()
        self._load(db, import_service, user.id, self._meals()[:1])
        db.query(SeriesSample).update({SeriesSample.entry_key: ""})
        later = {**self._loose("snack-kcal", self.ENERGY, 90, "Cal"), "startDate": "2026-09-18T16:00:00Z"}
        later["endDate"] = later["startDate"]

        self._load(db, import_service, user.id, [later])

        assert self._values(db, user.id) == {"dietary_energy_consumed": [90.0, 520.0]}

    def test_items_without_ids_keep_the_last_value(self, db: Session, import_service: ImportService) -> None:
        """Without ids a resent item and a second item look the same, so one value stays."""
        user = UserFactory()
        self._load(
            db,
            import_service,
            user.id,
            [self._loose(None, self.ENERGY, 520, "Cal"), self._loose(None, self.ENERGY, 610, "Cal")],
        )

        assert self._values(db, user.id) == {"dietary_energy_consumed": [610.0]}

    def test_an_item_with_an_id_too_long_to_key_is_stored_without_one(
        self, db: Session, import_service: ImportService
    ) -> None:
        """The batch is not lost to an id the key column can't hold."""
        user = UserFactory()
        self._load(db, import_service, user.id, [self._loose("x" * 101, self.ENERGY, 520, "Cal")])

        assert self._values(db, user.id) == {"dietary_energy_consumed": [520.0]}
        assert db.query(SeriesSample.entry_key).join(DataSource).filter(DataSource.user_id == user.id).scalar() == ""

    def test_other_series_at_one_instant_keep_the_last_value(self, db: Session, import_service: ImportService) -> None:
        user = UserFactory()
        self._load(
            db,
            import_service,
            user.id,
            [
                self._loose("hr-1", "HKQuantityTypeIdentifierHeartRate", 70, "count/min"),
                self._loose("hr-2", "HKQuantityTypeIdentifierHeartRate", 75, "count/min"),
            ],
        )

        assert self._values(db, user.id) == {"heart_rate": [75.0]}

    def test_intake_from_other_writers_keeps_the_last_value(self, db: Session) -> None:
        """Only the SDK import sets an entry key."""
        user = UserFactory()
        at = datetime(2026, 9, 18, 12, tzinfo=UTC)
        samples = [
            TimeSeriesSampleCreate(
                user_id=user.id,
                source="google_health",
                provider=ProviderName.GOOGLE_HEALTH,
                recorded_at=at,
                value=Decimal(value),
                series_type=SeriesType.dietary_energy_consumed,
            )
            for value in ("520", "610")
        ]

        DataPointSeriesRepository(SeriesSample).bulk_create(db, samples)

        assert self._values(db, user.id) == {"dietary_energy_consumed": [610.0]}


class TestSDKImportAndroidFoodCorrelation:
    """Health Connect (Samsung Health / Google Health Connect) uses its own correlation
    type ("FOOD") and its own dietary metric type names (DIETARY_ENERGY, DIETARY_PROTEIN,
    ...) - distinct strings from Apple HealthKit, but the same grouping mechanism."""

    @pytest.fixture
    def import_service(self) -> ImportService:
        return ImportService()

    def test_real_health_connect_payload_saves_meal_and_nutrients(
        self, db: Session, import_service: ImportService
    ) -> None:
        user = UserFactory()
        user_id = str(user.id)
        source = {
            "appId": "com.example.nutrition",
            "deviceId": None,
            "deviceName": None,
            "deviceManufacturer": None,
            "deviceModel": None,
            "deviceType": None,
            "recordingMethod": "manual",
        }
        payload = {
            "provider": "google",
            "sdkVersion": "0.13.0",
            "syncTimestamp": "2026-09-25T12:00:00Z",
            "data": {
                "records": [
                    {
                        "id": "meal-1",
                        "type": "FOOD",
                        "startDate": "2026-09-25T18:30:00Z",
                        "endDate": "2026-09-25T18:45:00Z",
                        "zoneOffset": "+02:00",
                        "source": source,
                        "value": 1.0,
                        "unit": None,
                        "parentId": None,
                        "metadata": {"title": "Chicken rice", "mealType": "dinner"},
                    },
                    {
                        "id": "meal-1-energy",
                        "type": "DIETARY_ENERGY",
                        "startDate": "2026-09-25T18:30:00Z",
                        "endDate": "2026-09-25T18:45:00Z",
                        "zoneOffset": "+02:00",
                        "source": source,
                        "value": 550.0,
                        "unit": "kcal",
                        "parentId": "meal-1",
                        "metadata": None,
                    },
                    {
                        "id": "meal-1-protein",
                        "type": "DIETARY_PROTEIN",
                        "startDate": "2026-09-25T18:30:00Z",
                        "endDate": "2026-09-25T18:45:00Z",
                        "zoneOffset": "+02:00",
                        "source": source,
                        "value": 32.0,
                        "unit": "g",
                        "parentId": "meal-1",
                        "metadata": None,
                    },
                    {
                        "id": "meal-1-caffeine",
                        "type": "DIETARY_CAFFEINE",
                        "startDate": "2026-09-25T18:30:00Z",
                        "endDate": "2026-09-25T18:45:00Z",
                        "zoneOffset": "+02:00",
                        "source": source,
                        "value": 40.0,
                        "unit": "mg",
                        "parentId": "meal-1",
                        "metadata": None,
                    },
                ],
                "workouts": [],
                "sleep": [],
            },
        }

        result = import_service.load_data(db, payload, user_id)
        assert result["meals_saved"] == 1

        meal = db.query(EventRecord).filter(EventRecord.category == "meal").one()
        assert meal.external_id == "meal-1"
        detail = db.query(MealDetails).filter(MealDetails.record_id == meal.id).one()
        assert detail.title == "Chicken rice"
        assert detail.meal_type == "dinner"

        assert detail.nutrients == {
            "dietary_energy_consumed": 550.0,
            "dietary_protein": 32.0,
            "dietary_caffeine": 40.0,
        }
        assert db.query(SeriesSample).join(DataSource).filter(DataSource.user_id == user.id).count() == 0

        meals = event_record_service.get_meals(db, user.id, EventRecordQueryParams()).data
        assert meals[0].calories_kcal == 550.0
        assert meals[0].macros is not None
        assert meals[0].macros.protein_g == 32.0

    def test_new_dietary_types_added_for_health_connect_resolve(self) -> None:
        """Regression test: DIETARY_TRANS_FAT, DIETARY_ENERGY_FROM_FAT,
        DIETARY_UNSATURATED_FAT and DIETARY_FOLIC_ACID have no HealthKit counterpart -
        HealthKit has no dietary trans fat identifier at all, so this is Health
        Connect/Samsung only, unlike the others which are Health Connect only."""
        assert get_series_type_from_metric_type("DIETARY_TRANS_FAT") == SeriesType.dietary_fat_trans
        assert get_series_type_from_metric_type("HKQuantityTypeIdentifierDietaryFatTrans") is None
        assert get_series_type_from_metric_type("DIETARY_ENERGY_FROM_FAT") == SeriesType.dietary_energy_from_fat
        assert get_series_type_from_metric_type("DIETARY_UNSATURATED_FAT") == SeriesType.dietary_fat_unsaturated
        assert get_series_type_from_metric_type("DIETARY_FOLIC_ACID") == SeriesType.dietary_folic_acid


class TestSDKWorkoutRouteAndSamples:
    """workouts[].route and workouts[].samples become per-point series when ingest_workout_samples is on."""

    @pytest.fixture
    def import_service(self) -> ImportService:
        return ImportService()

    @pytest.fixture(autouse=True)
    def ingest_workout_samples(self) -> Any:
        with patch("app.services.sdk.import_service.settings", ingest_workout_samples=True) as mock_settings:
            yield mock_settings

    @staticmethod
    def _apple_payload() -> dict[str, Any]:
        """iOS SDK shape: route only, no samples."""
        return {
            **SDK_ENVELOPE,
            "data": {
                "workouts": [
                    {
                        "id": "ROUTE-0000-1111-2222-333344445555",
                        "type": "running",
                        "startDate": "2025-05-01T06:00:00Z",
                        "endDate": "2025-05-01T06:30:00Z",
                        "zoneOffset": "+02:00",
                        "source": {
                            "name": "Apple Watch",
                            "bundleIdentifier": "com.apple.health",
                            "deviceManufacturer": "Apple Inc.",
                            "deviceModel": "Watch",
                            "productType": "Watch7,5",
                        },
                        "values": [{"type": "duration", "unit": "s", "value": 1800}],
                        "route": [
                            {
                                "timestamp": "2025-05-01T06:00:01Z",
                                "latitude": 52.229676,
                                "longitude": 21.012229,
                                "altitudeM": 101.5,
                                "horizontalAccuracyM": 3.5,
                                "verticalAccuracyM": 2.0,
                                "speedMps": 2.9,
                                "courseDeg": 90.0,
                            },
                            {
                                "timestamp": "2025-05-01T06:00:02Z",
                                "latitude": 52.229701,
                                "longitude": 21.012301,
                                "altitudeM": 101.7,
                                "horizontalAccuracyM": 4.0,
                                "verticalAccuracyM": 2.0,
                            },
                        ],
                        "samples": None,
                    }
                ],
            },
        }

    @staticmethod
    def _samsung_payload() -> dict[str, Any]:
        """Samsung SDK shape: ExerciseSession route + log samples."""
        ts = "2026-02-24T06:01:00Z"
        return {
            "provider": "samsung",
            "sdkVersion": "0.9.0",
            "syncTimestamp": "2026-02-24T10:00:00Z",
            "data": {
                "workouts": [
                    {
                        "id": "wrk-001-s0",
                        "parentId": "wrk-001",
                        "type": "RUNNING",
                        "startDate": "2026-02-24T06:00:00Z",
                        "endDate": "2026-02-24T06:45:00Z",
                        "zoneOffset": "+01:00",
                        "source": {
                            "appId": "com.sec.android.app.shealth",
                            "deviceId": "R9ZW30ABC12",
                            "deviceName": "Galaxy Watch7",
                            "deviceManufacturer": "Samsung",
                            "deviceModel": "SM-R960",
                            "deviceType": "watch",
                        },
                        "values": [{"type": "duration", "value": 2700000, "unit": "ms"}],
                        "route": [
                            {
                                "timestamp": ts,
                                "latitude": 52.229676,
                                "longitude": 21.012229,
                                "altitudeM": 142.0,
                                "horizontalAccuracyM": 3.5,
                                "verticalAccuracyM": None,
                            }
                        ],
                        "samples": [
                            {"timestamp": ts, "type": "heartRate", "value": 110.0, "unit": "bpm"},
                            {"timestamp": ts, "type": "cadence", "value": 155.0, "unit": "spm"},
                            {"timestamp": ts, "type": "speed", "value": 1.8, "unit": "m/s"},
                            {"timestamp": ts, "type": "power", "value": 240.0, "unit": "W"},
                        ],
                    }
                ],
            },
        }

    @staticmethod
    def _series(db: Session, user_id: UUID) -> dict[SeriesType, list[SeriesSample]]:
        rows = (
            db.query(SeriesSample)
            .join(DataSource)
            .filter(DataSource.user_id == user_id)
            .order_by(SeriesSample.recorded_at)
            .all()
        )
        result: dict[SeriesType, list[SeriesSample]] = {}
        for row in rows:
            result.setdefault(get_series_type_from_id(row.series_type_definition_id), []).append(row)
        return result

    def test_ios_route_stored_as_latitude_longitude_elevation(self, db: Session, import_service: ImportService) -> None:
        user = UserFactory()

        result = import_service.load_data(db, self._apple_payload(), str(user.id))

        series = self._series(db, user.id)
        assert set(series) == {SeriesType.latitude, SeriesType.longitude, SeriesType.elevation}
        assert all(len(rows) == 2 for rows in series.values())
        assert result["records_saved"] == 6
        # Tolerance instead of equality: the value column precision is widened separately.
        assert abs(float(series[SeriesType.latitude][0].value) - 52.229676) < 0.001
        assert abs(float(series[SeriesType.longitude][0].value) - 21.012229) < 0.001
        assert series[SeriesType.elevation][1].value == Decimal("101.7")
        assert series[SeriesType.latitude][0].zone_offset == "+02:00"

    def test_route_and_samples_share_the_workout_data_source(self, db: Session, import_service: ImportService) -> None:
        user = UserFactory()

        import_service.load_data(db, self._samsung_payload(), str(user.id))

        workout = db.query(EventRecord).filter(EventRecord.category == "workout").one()
        series = self._series(db, user.id)
        assert {row.data_source_id for rows in series.values() for row in rows} == {workout.data_source_id}

    def test_samsung_samples_and_route_stored(self, db: Session, import_service: ImportService) -> None:
        user = UserFactory()

        import_service.load_data(db, self._samsung_payload(), str(user.id))

        series = self._series(db, user.id)
        values = {st: rows[0].value for st, rows in series.items()}
        assert values[SeriesType.heart_rate] == Decimal("110")
        assert values[SeriesType.cadence] == Decimal("155")
        assert values[SeriesType.speed] == Decimal("1.8")
        assert values[SeriesType.power] == Decimal("240")
        assert values[SeriesType.elevation] == Decimal("142")
        assert {SeriesType.latitude, SeriesType.longitude} <= set(series)

    def test_repush_upserts_instead_of_duplicating(self, db: Session, import_service: ImportService) -> None:
        user = UserFactory()
        payload = self._samsung_payload()

        first = import_service.load_data(db, payload, str(user.id))
        payload["data"]["workouts"][0]["samples"][0]["value"] = 112.0
        second = import_service.load_data(db, payload, str(user.id))

        series = self._series(db, user.id)
        assert all(len(rows) == 1 for rows in series.values())
        assert series[SeriesType.heart_rate][0].value == Decimal("112")
        assert first["records_inserted"] == 7
        assert second["records_inserted"] == 0
        assert second["records_updated"] == 7

    def test_standalone_heart_rate_at_the_same_timestamp_is_one_row(
        self, db: Session, import_service: ImportService
    ) -> None:
        """A heart rate record from the same device and second as a workout sample upserts into one row."""
        user = UserFactory()
        payload = self._samsung_payload()
        workout = payload["data"]["workouts"][0]
        payload["data"]["records"] = [
            {
                "id": "hr-1",
                "type": "HEART_RATE",
                "startDate": "2026-02-24T06:01:00Z",
                "endDate": "2026-02-24T06:01:00Z",
                "source": workout["source"],
                "value": 111.0,
                "unit": "bpm",
            }
        ]

        import_service.load_data(db, payload, str(user.id))

        assert len(self._series(db, user.id)[SeriesType.heart_rate]) == 1

    def test_unknown_sample_type_and_missing_timestamp_are_skipped(
        self, db: Session, import_service: ImportService
    ) -> None:
        user = UserFactory()
        payload = self._samsung_payload()
        workout = payload["data"]["workouts"][0]
        workout["route"] = [{"timestamp": None, "latitude": 1.0, "longitude": 2.0}]
        workout["samples"] = [
            {"timestamp": "2026-02-24T06:01:00Z", "type": "strideLength", "value": 1.1, "unit": "m"},
            {"timestamp": None, "type": "heartRate", "value": 120.0, "unit": "bpm"},
            {"timestamp": "2026-02-24T06:02:00Z", "type": "heartRate", "value": 121.0, "unit": "bpm"},
        ]

        with patch("app.services.sdk.import_service.logger", autospec=True) as logger:
            result = import_service.load_data(db, payload, str(user.id))

        assert result["workouts_saved"] == 1
        assert result["dropped"] == []
        assert {st: len(rows) for st, rows in self._series(db, user.id).items()} == {SeriesType.heart_rate: 1}
        assert logger.debug.call_args.args == ("Skipped workout samples with unsupported types or units",)

    def test_sample_with_unexpected_unit_is_skipped(self, db: Session, import_service: ImportService) -> None:
        """A km/h speed would land in the m/s series at the wrong scale, so it's not stored."""
        user = UserFactory()
        payload = self._samsung_payload()
        workout = payload["data"]["workouts"][0]
        workout["route"] = None
        workout["samples"] = [
            {"timestamp": "2026-02-24T06:01:00Z", "type": "speed", "value": 6.5, "unit": "km/h"},
            {"timestamp": "2026-02-24T06:02:00Z", "type": "speed", "value": 1.8, "unit": "M/S"},
            {"timestamp": "2026-02-24T06:03:00Z", "type": "cadence", "value": 85.0, "unit": "rpm"},
            {"timestamp": "2026-02-24T06:04:00Z", "type": "power", "value": 210.0, "unit": None},
        ]

        import_service.load_data(db, payload, str(user.id))

        series = self._series(db, user.id)
        assert [row.value for row in series[SeriesType.speed]] == [Decimal("1.8")]
        assert len(series[SeriesType.cadence]) == 1
        assert len(series[SeriesType.power]) == 1

    def test_malformed_route_point_or_sample_keeps_the_workout(
        self, db: Session, import_service: ImportService
    ) -> None:
        user = UserFactory()
        payload = self._samsung_payload()
        workout = payload["data"]["workouts"][0]
        workout["route"] += [
            {"timestamp": "2026-02-24T06:02:00Z", "latitude": "north", "longitude": 21.0},
            {"timestamp": "2026-02-24T06:03:00Z", "latitude": float("nan"), "longitude": 21.0},
        ]
        workout["samples"] += [
            {"timestamp": "not a date", "type": "heartRate", "value": 120.0},
            {"timestamp": "2026-02-24T06:03:00Z", "type": "heartRate", "value": float("inf"), "unit": "bpm"},
        ]

        result = import_service.load_data(db, payload, str(user.id))

        assert result["workouts_saved"] == 1
        assert result["dropped"] == []
        series = self._series(db, user.id)
        assert len(series[SeriesType.latitude]) == 1
        assert len(series[SeriesType.heart_rate]) == 1

    def test_nothing_stored_when_ingest_workout_samples_is_off(
        self, db: Session, import_service: ImportService, ingest_workout_samples: Any
    ) -> None:
        ingest_workout_samples.ingest_workout_samples = False
        user = UserFactory()

        result = import_service.load_data(db, self._samsung_payload(), str(user.id))

        assert result["workouts_saved"] == 1
        assert self._series(db, user.id) == {}


class TestSDKImportReproductiveHealth:
    """HealthKit and Health Connect reproductive health records become `reproductive_health` events."""

    @pytest.fixture
    def import_service(self) -> ImportService:
        return ImportService()

    @staticmethod
    def _record(
        record_id: str,
        record_type: str,
        value: float,
        *,
        start: str = "2026-11-01T00:00:00Z",
        end: str = "2026-11-02T00:00:00Z",
        unit: str | None = None,
        metadata: dict[str, Any] | None = None,
        app_id: str = "com.apple.Health",
    ) -> dict[str, Any]:
        return {
            "id": record_id,
            "type": record_type,
            "startDate": start,
            "endDate": end,
            "zoneOffset": "+01:00",
            "source": {"appId": app_id, "deviceModel": "iPhone15,2", "deviceType": "phone"},
            "value": value,
            "unit": unit,
            "parentId": None,
            "metadata": metadata,
        }

    @staticmethod
    def _payload(provider: str, records: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "provider": provider,
            "sdkVersion": "1.0.0",
            "syncTimestamp": "2026-11-02T08:00:00Z",
            "data": {"records": records},
        }

    @staticmethod
    def _entries(db: Session, user_id: UUID) -> list[tuple[EventRecord, ReproductiveHealthDetails]]:
        return (
            db.query(EventRecord, ReproductiveHealthDetails)
            .join(ReproductiveHealthDetails, ReproductiveHealthDetails.record_id == EventRecord.id)
            .join(DataSource, EventRecord.data_source_id == DataSource.id)
            .filter(DataSource.user_id == user_id, EventRecord.category == "reproductive_health")
            .order_by(EventRecord.external_id)
            .all()
        )

    def test_entries_of_one_day_are_all_saved(self, db: Session, import_service: ImportService) -> None:
        """Cycle Tracking logs flow, mucus and an ovulation test over the same day; each is its own entry."""
        user = UserFactory()
        payload = self._payload(
            "apple",
            [
                self._record(
                    "flow-1", "HKCategoryTypeIdentifierMenstrualFlow", 3, metadata={"HKMenstrualCycleStart": "1"}
                ),
                self._record("mucus-1", "HKCategoryTypeIdentifierCervicalMucusQuality", 5),
                self._record("ovulation-1", "HKCategoryTypeIdentifierOvulationTestResult", 2),
                self._record("pregnancy-1", "HKCategoryTypeIdentifierPregnancy", 0, end="2027-08-01T00:00:00Z"),
            ],
        )

        result = import_service.load_data(db, payload, str(user.id))

        assert result["reproductive_health_saved"] == 4
        assert result["unsupported_types"] == {}
        assert result["records_saved"] == 0
        # Per device type, as the export reports them.
        assert result["spans"].keys() == {
            "HKCategoryTypeIdentifierMenstrualFlow",
            "HKCategoryTypeIdentifierCervicalMucusQuality",
            "HKCategoryTypeIdentifierOvulationTestResult",
            "HKCategoryTypeIdentifierPregnancy",
        }
        stored = {record.external_id: (record.type, detail.value) for record, detail in self._entries(db, user.id)}
        assert stored == {
            "flow-1": ("menstrual_flow", "medium"),
            "mucus-1": ("cervical_mucus", "egg_white"),
            "ovulation-1": ("ovulation_test", "lh_surge"),
            "pregnancy-1": ("pregnancy", None),
        }
        flow = next(detail for record, detail in self._entries(db, user.id) if record.external_id == "flow-1")
        assert flow.cycle_start is True

    def test_a_resync_updates_entries_in_place(self, db: Session, import_service: ImportService) -> None:
        user = UserFactory()
        first = self._payload("apple", [self._record("flow-1", "HKCategoryTypeIdentifierMenstrualFlow", 2)])
        edited = self._payload("apple", [self._record("flow-1", "HKCategoryTypeIdentifierMenstrualFlow", 4)])

        assert import_service.load_data(db, first, str(user.id))["reproductive_health_saved"] == 1
        assert import_service.load_data(db, edited, str(user.id))["reproductive_health_saved"] == 0

        entries = self._entries(db, user.id)
        assert len(entries) == 1
        assert entries[0][1].value == "heavy"

    def test_a_value_cleared_on_the_phone_is_cleared_here(self, db: Session, import_service: ImportService) -> None:
        """Health Connect edits a record under its id: protection back to unknown, sensation removed."""
        user = UserFactory()
        app_id = "com.google.android.apps.healthdata"
        first = self._payload(
            "health_connect",
            [
                self._record("hc-sex-1", "SEXUAL_ACTIVITY", 1, app_id=app_id),
                self._record("hc-mucus-1", "CERVICAL_MUCUS", 3, metadata={"sensation": "light"}, app_id=app_id),
            ],
        )
        edited = self._payload(
            "health_connect",
            [
                self._record("hc-sex-1", "SEXUAL_ACTIVITY", 0, app_id=app_id),
                self._record("hc-mucus-1", "CERVICAL_MUCUS", 3, metadata={"sensation": "unknown"}, app_id=app_id),
            ],
        )

        import_service.load_data(db, first, str(user.id))
        import_service.load_data(db, edited, str(user.id))
        db.expire_all()

        details = {record.external_id: detail for record, detail in self._entries(db, user.id)}
        assert details["hc-sex-1"].protection_used is None
        assert details["hc-mucus-1"].value == "creamy"
        assert details["hc-mucus-1"].cervical_mucus_sensation is None

    def test_health_connect_period_and_flow(self, db: Session, import_service: ImportService) -> None:
        user = UserFactory()
        payload = self._payload(
            "health_connect",
            [
                self._record(
                    "hc-period-1",
                    "MENSTRUAL_PERIOD",
                    1,
                    start="2026-11-01T06:00:00Z",
                    end="2026-11-05T06:00:00Z",
                    app_id="com.google.android.apps.healthdata",
                ),
                self._record(
                    "hc-flow-1",
                    "MENSTRUAL_FLOW",
                    2,
                    start="2026-11-01T08:00:00Z",
                    end="2026-11-01T08:00:00Z",
                    metadata={"flow": "medium"},
                    app_id="com.google.android.apps.healthdata",
                ),
            ],
        )

        import_service.load_data(db, payload, str(user.id))

        page = event_record_service.get_reproductive_health(db, user.id, EventRecordQueryParams())
        by_type = {entry.type: entry for entry in page.data}
        assert by_type["menstrual_period"].value is None
        assert by_type["menstrual_period"].end_time - by_type["menstrual_period"].start_time == timedelta(days=4)
        assert by_type["menstrual_flow"].value == "medium"
        assert by_type["menstrual_flow"].source.provider == "health_connect"

    def test_a_record_without_id_is_skipped(self, db: Session, import_service: ImportService) -> None:
        user = UserFactory()
        record = self._record("x", "HKCategoryTypeIdentifierLactation", 0)
        record["id"] = None

        result = import_service.load_data(db, self._payload("apple", [record]), str(user.id))

        assert result["reproductive_health_saved"] == 0
        assert self._entries(db, user.id) == []

    @pytest.mark.parametrize(
        ("provider", "record_type", "unit"),
        [
            ("apple", "HKQuantityTypeIdentifierBasalBodyTemperature", "degC"),
            ("health_connect", "BASAL_BODY_TEMPERATURE", "°C"),
        ],
    )
    def test_basal_body_temperature_has_its_own_series(
        self, db: Session, import_service: ImportService, provider: str, record_type: str, unit: str
    ) -> None:
        user = UserFactory()
        record = self._record(
            "bbt-1", record_type, 36.45, start="2026-11-01T06:30:00Z", end="2026-11-01T06:30:00Z", unit=unit
        )

        result = import_service.load_data(db, self._payload(provider, [record]), str(user.id))

        assert result["types"] == ["basal_body_temperature"]
        sample = db.query(SeriesSample).join(DataSource).filter(DataSource.user_id == user.id).one()
        assert get_series_type_from_id(sample.series_type_definition_id) == SeriesType.basal_body_temperature
        assert sample.value == Decimal("36.45")

    def test_webhook_fires_once_per_new_entry(self, db: Session, import_service: ImportService) -> None:
        user = UserFactory()
        payload = self._payload(
            "apple",
            [
                self._record(
                    "sex-1",
                    "HKCategoryTypeIdentifierSexualActivity",
                    0,
                    metadata={"HKSexualActivityProtectionUsed": "0"},
                )
            ],
        )

        with (
            patch("app.services.event_record_service.svix_service.is_enabled", return_value=True),
            patch("app.services.event_record_service.on_reproductive_health_created") as created,
        ):
            import_service.load_data(db, payload, str(user.id))
            import_service.load_data(db, payload, str(user.id))

        created.assert_called_once()
        assert created.call_args.kwargs["entry_type"] == "sexual_activity"
        assert created.call_args.kwargs["protection_used"] is False


class TestSDKImportReplaceRanges:
    """`replaceRanges` deletes what the user's sources hold of a type in a range before the batch refills it."""

    DAY = "2026-12-15"

    @pytest.fixture
    def import_service(self) -> ImportService:
        return ImportService()

    @staticmethod
    def _record(
        record_id: str, record_type: str, at: str, value: float, app_id: str = "com.apple.health"
    ) -> dict[str, Any]:
        return {
            "id": record_id,
            "type": record_type,
            "startDate": at,
            "endDate": at,
            "zoneOffset": "+01:00",
            "source": {"appId": app_id, "deviceModel": "Watch7,1", "deviceType": "watch"},
            "value": value,
            "unit": "count/min" if "HeartRate" in record_type else "count",
            "parentId": None,
            "metadata": None,
        }

    def _heart_rate(self, record_id: str, at: str, value: float, app_id: str = "com.apple.health") -> dict[str, Any]:
        return self._record(record_id, "HKQuantityTypeIdentifierHeartRate", at, value, app_id)

    def _range(self, record_type: str = "HKQuantityTypeIdentifierHeartRate", day: str = DAY) -> dict[str, str]:
        start = f"{day}T00:00:00Z"
        return {"type": record_type, "start": start, "end": f"{self._next(day)}T00:00:00Z"}

    @staticmethod
    def _next(day: str) -> str:
        return (date.fromisoformat(day) + timedelta(days=1)).isoformat()

    @staticmethod
    def _payload(records: list[dict[str, Any]], ranges: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        data: dict[str, Any] = {"records": records}
        if ranges is not None:
            data["replaceRanges"] = ranges
        return {**SDK_ENVELOPE, "data": data}

    @staticmethod
    def _stored(db: Session, user_id: UUID, series_type: SeriesType) -> list[tuple[str, Decimal]]:
        rows = (
            db.query(SeriesSample.recorded_at, SeriesSample.value)
            .join(DataSource, SeriesSample.data_source_id == DataSource.id)
            .filter(
                DataSource.user_id == user_id,
                SeriesSample.series_type_definition_id == get_series_type_id(series_type),
            )
            .order_by(SeriesSample.recorded_at)
            .all()
        )
        return [(recorded_at.isoformat(), value) for recorded_at, value in rows]

    def _seed(self, db: Session, import_service: ImportService, user_id: UUID) -> None:
        import_service.load_data(
            db,
            self._payload(
                [
                    self._heart_rate("hr-1", f"{self.DAY}T08:00:00Z", 60),
                    self._heart_rate("hr-2", f"{self.DAY}T09:00:00Z", 70, app_id="com.ouraring.oura"),
                    self._heart_rate("hr-3", f"{self.DAY}T10:00:00Z", 80),
                ]
            ),
            str(user_id),
        )

    def test_the_day_is_replaced_across_all_sources(self, db: Session, import_service: ImportService) -> None:
        """The device resends the day without the deleted reading; the reading goes, the others stay."""
        user = UserFactory()
        self._seed(db, import_service, user.id)

        result = import_service.load_data(
            db,
            self._payload(
                [
                    self._heart_rate("hr-1", f"{self.DAY}T08:00:00Z", 60),
                    self._heart_rate("hr-3", f"{self.DAY}T10:00:00Z", 80),
                ],
                [self._range()],
            ),
            str(user.id),
        )

        assert result["records_replaced"] == 3
        assert self._stored(db, user.id, SeriesType.heart_rate) == [
            ("2026-12-15T08:00:00+00:00", Decimal(60)),
            ("2026-12-15T10:00:00+00:00", Decimal(80)),
        ]

    def test_an_empty_day_only_deletes(self, db: Session, import_service: ImportService) -> None:
        """The deleted reading was the day's last one; the device sends the range with no records."""
        user = UserFactory()
        self._seed(db, import_service, user.id)

        result = import_service.load_data(db, self._payload([], [self._range()]), str(user.id))

        assert result["records_replaced"] == 3
        assert self._stored(db, user.id, SeriesType.heart_rate) == []

    def test_other_types_days_and_users_are_kept(self, db: Session, import_service: ImportService) -> None:
        user = UserFactory()
        other = UserFactory()
        self._seed(db, import_service, user.id)
        self._seed(db, import_service, other.id)
        import_service.load_data(
            db,
            self._payload(
                [
                    self._record("steps-1", "HKQuantityTypeIdentifierStepCount", f"{self.DAY}T08:00:00Z", 100),
                    self._heart_rate("hr-next", f"{self._next(self.DAY)}T08:00:00Z", 90),
                ]
            ),
            str(user.id),
        )

        import_service.load_data(db, self._payload([], [self._range()]), str(user.id))

        assert self._stored(db, user.id, SeriesType.heart_rate) == [("2026-12-16T08:00:00+00:00", Decimal(90))]
        assert len(self._stored(db, user.id, SeriesType.steps)) == 1
        assert len(self._stored(db, other.id, SeriesType.heart_rate)) == 3

    def test_food_and_water_are_never_replaced(self, db: Session, import_service: ImportService) -> None:
        """Their items are removed by id; a range for them is ignored."""
        user = UserFactory()
        water = self._record("water-1", "HKQuantityTypeIdentifierDietaryWater", f"{self.DAY}T08:00:00Z", 250)
        water["unit"] = "mL"
        import_service.load_data(db, self._payload([water]), str(user.id))

        result = import_service.load_data(
            db, self._payload([], [self._range("HKQuantityTypeIdentifierDietaryWater")]), str(user.id)
        )

        assert result["records_replaced"] == 0
        assert len(self._stored(db, user.id, SeriesType.hydration)) == 1

    def test_the_deleted_days_are_queued_for_the_rollup(
        self, db: Session, import_service: ImportService, mocker: MockerFixture
    ) -> None:
        user = UserFactory()
        self._seed(db, import_service, user.id)
        queued = mocker.patch("app.repositories.data_point_series_repository.mark_dirty_days")

        import_service.load_data(db, self._payload([], [self._range()]), str(user.id))

        days = {day for call in queued.call_args_list for _, day in call.args[1]}
        assert {day.isoformat() for day in days} == {self.DAY}
        sources = {source for call in queued.call_args_list for source, _ in call.args[1]}
        assert len(sources) == 2

    @pytest.mark.parametrize(
        "bad",
        [
            {
                "type": "HKQuantityTypeIdentifierHeartRate",
                "start": "2026-12-15T00:00:00Z",
                "end": "2026-12-15T00:00:00Z",
            },
            {
                "type": "HKQuantityTypeIdentifierHeartRate",
                "start": "2026-12-15T00:00:00Z",
                "end": "2026-12-17T00:00:00Z",
            },
            {"type": "HKQuantityTypeIdentifierHeartRate", "start": "2026-12-15T00:00:00", "end": "2026-12-16T00:00:00"},
        ],
        ids=["empty", "over-a-day", "no-offset"],
    )
    def test_an_invalid_range_is_dropped_and_the_batch_kept(
        self, db: Session, import_service: ImportService, bad: dict[str, str]
    ) -> None:
        user = UserFactory()
        self._seed(db, import_service, user.id)

        result = import_service.load_data(
            db, self._payload([self._heart_rate("hr-4", f"{self.DAY}T11:00:00Z", 90)], [bad]), str(user.id)
        )

        assert result["records_replaced"] == 0
        assert [d["collection"] for d in result["dropped"]] == ["replaceRanges"]
        assert len(self._stored(db, user.id, SeriesType.heart_rate)) == 4

    def _day_aggregates(self, db: Session, user_id: UUID) -> int:
        return (
            db.query(SeriesAggregate)
            .join(DataSource, SeriesAggregate.data_source_id == DataSource.id)
            .filter(DataSource.user_id == user_id)
            .count()
        )

    def _aggregate_each_source(self, db: Session, user_id: UUID) -> None:
        for source in db.query(DataSource).filter(DataSource.user_id == user_id):
            db.add(
                SeriesAggregate(
                    id=uuid4(),
                    data_source_id=source.id,
                    series_type_definition_id=get_series_type_id(SeriesType.heart_rate),
                    period_kind=PeriodKind.DAY,
                    period_start=datetime(2026, 12, 14, 23, tzinfo=UTC),
                    period_end=datetime(2026, 12, 15, 23, tzinfo=UTC),
                    zone_offset="+01:00",
                    computed_by=ComputedBy.OPEN_WEARABLES,
                    avg=Decimal(70),
                    count=1,
                )
            )
        db.flush()

    def test_an_emptied_day_loses_its_aggregate(self, db: Session, import_service: ImportService) -> None:
        """The rollup only replaces days it still finds samples in, so the stale summary goes with the samples."""
        user = UserFactory()
        self._seed(db, import_service, user.id)
        self._aggregate_each_source(db, user.id)

        import_service.load_data(db, self._payload([], [self._range()]), str(user.id))

        assert self._day_aggregates(db, user.id) == 0

    def test_a_refilled_day_keeps_its_aggregate_for_the_rollup(
        self, db: Session, import_service: ImportService
    ) -> None:
        user = UserFactory()
        self._seed(db, import_service, user.id)
        self._aggregate_each_source(db, user.id)

        import_service.load_data(
            db,
            self._payload(
                [
                    self._heart_rate("hr-1", f"{self.DAY}T08:00:00Z", 60),
                    self._heart_rate("hr-2", f"{self.DAY}T09:00:00Z", 70, app_id="com.ouraring.oura"),
                ],
                [self._range()],
            ),
            str(user.id),
        )

        assert self._day_aggregates(db, user.id) == 2

    def test_a_series_several_types_share_is_never_replaced(self, db: Session, import_service: ImportService) -> None:
        """Exercise and move time both land in exercise_time; a range of one would delete the other."""
        user = UserFactory()
        move = self._record("move-1", "HKQuantityTypeIdentifierAppleMoveTime", f"{self.DAY}T08:00:00Z", 5)
        move["unit"] = "min"
        import_service.load_data(db, self._payload([move]), str(user.id))

        result = import_service.load_data(
            db, self._payload([], [self._range("HKQuantityTypeIdentifierAppleExerciseTime")]), str(user.id)
        )

        assert result["records_replaced"] == 0
        assert len(self._stored(db, user.id, SeriesType.exercise_time)) == 1

    def test_a_range_is_skipped_when_validation_drops_one_of_its_records(
        self, db: Session, import_service: ImportService
    ) -> None:
        """The batch can't refill the range in full, so the stored copy of the dropped record stays."""
        user = UserFactory()
        self._seed(db, import_service, user.id)
        broken = self._heart_rate("hr-2", f"{self.DAY}T09:00:00Z", 70)
        broken["startDate"] = "not a date"

        result = import_service.load_data(
            db,
            self._payload([self._heart_rate("hr-1", f"{self.DAY}T08:00:00Z", 60), broken], [self._range()]),
            str(user.id),
        )

        assert result["records_replaced"] == 0
        assert len(self._stored(db, user.id, SeriesType.heart_rate)) == 3

    def test_a_dropped_record_under_another_name_of_the_series_blocks_its_range(
        self, db: Session, import_service: ImportService
    ) -> None:
        user = UserFactory()
        self._seed(db, import_service, user.id)
        broken = self._record("hr-2", "HEART_RATE", "not a date", 70)

        result = import_service.load_data(db, self._payload([broken], [self._range()]), str(user.id))

        assert result["records_replaced"] == 0
        assert len(self._stored(db, user.id, SeriesType.heart_rate)) == 3

    def test_a_days_frozen_aggregate_outlives_its_late_sample(self, db: Session, import_service: ImportService) -> None:
        """Retention deleted the day; the summary is all that is left of it."""
        user = UserFactory()
        self._seed(db, import_service, user.id)
        self._aggregate_each_source(db, user.id)
        setting = db.get(ArchivalSetting, 1) or ArchivalSetting(id=1)
        setting.deleted_before = date.fromisoformat(self._next(self.DAY))
        db.add(setting)
        db.flush()

        import_service.load_data(db, self._payload([], [self._range()]), str(user.id))

        assert self._day_aggregates(db, user.id) == 2

    def test_a_source_retention_reached_keeps_its_days_aggregate(
        self, db: Session, import_service: ImportService
    ) -> None:
        """An unfinished retention run has deleted this source's day; the other source's day is still live."""
        user = UserFactory()
        self._seed(db, import_service, user.id)
        self._aggregate_each_source(db, user.id)
        sources = db.query(DataSource).filter(DataSource.user_id == user.id).order_by(DataSource.id).all()
        mark_source_deleted_before(sources[0].id, date.fromisoformat(self._next(self.DAY)))

        import_service.load_data(db, self._payload([], [self._range()]), str(user.id))

        kept = db.query(SeriesAggregate.data_source_id).join(DataSource).filter(DataSource.user_id == user.id).all()
        assert kept == [(sources[0].id,)]

    def test_the_batchs_own_workout_samples_are_kept(self, db: Session, import_service: ImportService) -> None:
        user = UserFactory()
        payload = TestSDKWorkoutRouteAndSamples._samsung_payload()
        payload["data"]["replaceRanges"] = [self._range("HEART_RATE", "2026-02-24")]

        with patch("app.services.sdk.import_service.settings", ingest_workout_samples=True):
            import_service.load_data(db, payload, str(user.id))

        assert self._stored(db, user.id, SeriesType.heart_rate) == [("2026-02-24T06:01:00+00:00", Decimal(110))]

    def test_a_batch_without_ranges_only_upserts(self, db: Session, import_service: ImportService) -> None:
        user = UserFactory()
        self._seed(db, import_service, user.id)

        result = import_service.load_data(
            db, self._payload([self._heart_rate("hr-1", f"{self.DAY}T08:00:00Z", 61)]), str(user.id)
        )

        assert result["records_replaced"] == 0
        assert len(self._stored(db, user.id, SeriesType.heart_rate)) == 3
