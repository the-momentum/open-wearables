"""
Tests for process_apple_upload Celery task.

Tests Apple Health data import processing with user validation.
"""

import json
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from app.config import settings
from app.integrations.celery.tasks.process_sdk_upload_task import _batch_outcomes, process_sdk_upload
from app.models import SyncRun, SyncRunDataType
from app.schemas.responses.upload import UploadDataResponse
from app.schemas.sync_status import DataTypeKind, SyncScope, SyncStatus
from tests.factories import UserFactory


class TestProcessSDKUploadTask:
    """Test suite for process_sdk_upload task."""

    def test_process_sdk_upload_with_nonexistent_user(self, mocker: MockerFixture) -> None:
        """Verify task gracefully handles non-existent user_id."""
        mock_user_repo_class = mocker.patch(
            "app.integrations.celery.tasks.process_sdk_upload_task.UserRepository", autospec=True
        )
        mock_session_local = mocker.patch(
            "app.integrations.celery.tasks.process_sdk_upload_task.SessionLocal", autospec=True
        )
        # Arrange
        non_existent_user_id = str(uuid4())
        mock_db = MagicMock(spec=Session)
        mock_session_local.return_value.__enter__ = MagicMock(return_value=mock_db)
        mock_session_local.return_value.__exit__ = MagicMock(return_value=None)

        mock_user_repo = mock_user_repo_class.return_value
        mock_user_repo.get.return_value = None  # User not found

        # Act
        result = process_sdk_upload(
            content='{"data":{"workouts":[],"records":[]}}',
            content_type="application/json",
            user_id=non_existent_user_id,
            provider="apple",
        )

        # Assert
        assert result["status"] == "skipped"
        assert result["reason"] == "user_not_found"

    def test_process_sdk_upload_with_invalid_uuid(self) -> None:
        """Verify task handles invalid UUID format gracefully."""
        result = process_sdk_upload(
            content='{"data":{"workouts":[],"records":[]}}',
            content_type="application/json",
            user_id="not-a-valid-uuid",
            provider="apple",
        )

        assert result["status"] == "error"
        assert result["reason"] == "invalid_user_id"

    def test_process_sdk_upload_success_apple(self, mocker: MockerFixture, db: Session) -> None:
        """Test successful processing with apple provider."""
        mock_user_repo_class = mocker.patch(
            "app.integrations.celery.tasks.process_sdk_upload_task.UserRepository", autospec=True
        )
        mock_session_local = mocker.patch(
            "app.integrations.celery.tasks.process_sdk_upload_task.SessionLocal", autospec=True
        )
        mock_sdk_import_service = mocker.patch(
            "app.integrations.celery.tasks.process_sdk_upload_task.sdk_import_service", autospec=True
        )
        # Arrange
        user = UserFactory()
        mock_session_local.return_value.__enter__ = MagicMock(return_value=db)
        mock_session_local.return_value.__exit__ = MagicMock(return_value=None)

        mock_user_repo = mock_user_repo_class.return_value
        mock_user_repo.get.return_value = user

        mock_response = UploadDataResponse(status_code=200, response="Import successful")
        mock_sdk_import_service.import_data_from_request.return_value = mock_response

        content = '{"data":{"workouts":[],"records":[]}}'
        content_type = "application/json"

        # Act
        result = process_sdk_upload(
            content=content,
            content_type=content_type,
            user_id=str(user.id),
            provider="apple",
        )

        # Assert
        assert result["status_code"] == 200
        mock_sdk_import_service.import_data_from_request.assert_called_once()

    @pytest.mark.parametrize(("records_saved", "rolls_up"), [(3, True), (0, False)])
    def test_a_saved_batch_rolls_its_days_up_right_away(
        self, mocker: MockerFixture, db: Session, records_saved: int, rolls_up: bool
    ) -> None:
        """The SDK sends no day values: its days and summaries are ours, so they wait for no 15-minute run."""
        mock_user_repo_class = mocker.patch(
            "app.integrations.celery.tasks.process_sdk_upload_task.UserRepository", autospec=True
        )
        mock_session_local = mocker.patch(
            "app.integrations.celery.tasks.process_sdk_upload_task.SessionLocal", autospec=True
        )
        mock_sdk_import_service = mocker.patch(
            "app.integrations.celery.tasks.process_sdk_upload_task.sdk_import_service", autospec=True
        )
        user = UserFactory()
        mock_session_local.return_value.__enter__ = MagicMock(return_value=db)
        mock_session_local.return_value.__exit__ = MagicMock(return_value=None)
        mock_user_repo_class.return_value.get.return_value = user
        mock_sdk_import_service.import_data_from_request.return_value = UploadDataResponse(
            status_code=200, response="ok", records_saved=records_saved
        )

        with patch("app.integrations.rollup_queue.roll_up_soon", autospec=True) as roll_up_soon:
            process_sdk_upload(content="{}", content_type="application/json", user_id=str(user.id), provider="apple")

        assert roll_up_soon.called is rolls_up

    def test_process_sdk_upload_user_check_uses_correct_uuid(self, mocker: MockerFixture) -> None:
        """Verify the user repository is called with the correct UUID."""
        mock_user_repo_class = mocker.patch(
            "app.integrations.celery.tasks.process_sdk_upload_task.UserRepository", autospec=True
        )
        mock_session_local = mocker.patch(
            "app.integrations.celery.tasks.process_sdk_upload_task.SessionLocal", autospec=True
        )
        # Arrange
        user_id = str(uuid4())
        mock_db = MagicMock(spec=Session)
        mock_session_local.return_value.__enter__ = MagicMock(return_value=mock_db)
        mock_session_local.return_value.__exit__ = MagicMock(return_value=None)

        mock_user_repo = mock_user_repo_class.return_value
        mock_user_repo.get.return_value = None

        # Act
        process_sdk_upload(
            content='{"data":{}}',
            content_type="application/json",
            user_id=user_id,
            provider="apple",
        )

        # Assert
        from uuid import UUID

        mock_user_repo.get.assert_called_once()
        call_args = mock_user_repo.get.call_args
        assert call_args[0][0] == mock_db
        assert call_args[0][1] == UUID(user_id)


_MODULE = "app.integrations.celery.tasks.process_sdk_upload_task"
_PAYLOAD_REF = "s3://bucket/raw/apple/sdk/2026-08-26/user/x.json"


class TestOffloadedPayload:
    """The body is fetched in the worker, so the broker only ever carries a reference."""

    def test_content_is_loaded_from_the_reference(self, mocker: MockerFixture) -> None:
        mock_user_repo_class = mocker.patch(f"{_MODULE}.UserRepository", autospec=True)
        mock_session_local = mocker.patch(f"{_MODULE}.SessionLocal", autospec=True)
        mock_get_payload = mocker.patch(f"{_MODULE}.get_payload_from_s3", autospec=True)
        mock_get_payload.return_value = '{"data":{"records":[]}}'
        mock_session_local.return_value.__enter__ = MagicMock(return_value=MagicMock(spec=Session))
        mock_session_local.return_value.__exit__ = MagicMock(return_value=None)
        mock_user_repo = mock_user_repo_class.return_value
        mock_user_repo.get.return_value = None

        result = process_sdk_upload(
            content=None,
            content_type="application/json",
            user_id=str(uuid4()),
            provider="apple",
            payload_ref=_PAYLOAD_REF,
        )

        mock_get_payload.assert_called_once_with(_PAYLOAD_REF)
        assert result["reason"] == "user_not_found"

    def test_read_failure_propagates(self, mocker: MockerFixture) -> None:
        """Swallowing this would drop the batch silently; raising reports it to Sentry."""
        mock_get_payload = mocker.patch(f"{_MODULE}.get_payload_from_s3", autospec=True)
        mock_get_payload.side_effect = RuntimeError("S3 unavailable")

        with pytest.raises(RuntimeError, match="S3 unavailable"):
            process_sdk_upload(
                content=None,
                content_type="application/json",
                user_id=str(uuid4()),
                provider="apple",
                payload_ref=_PAYLOAD_REF,
            )

    def test_neither_content_nor_reference_is_reported(self) -> None:
        result = process_sdk_upload(
            content=None,
            content_type="application/json",
            user_id=str(uuid4()),
            provider="apple",
        )

        assert result["reason"] == "missing_payload"


def _run_offloaded_batch(db: Session, user: Any, *, archival: str, status_code: int = 200) -> MagicMock:
    """Process an offloaded batch; returns the delete_payload_from_s3 mock."""
    response = UploadDataResponse(status_code=status_code, response="done")

    with (
        patch(f"{_MODULE}.delete_payload_from_s3", autospec=True) as mock_delete,
        patch(f"{_MODULE}.get_payload_from_s3", autospec=True, return_value='{"data":{"records":[]}}'),
        patch(f"{_MODULE}.sdk_import_service", autospec=True) as mock_import,
        patch(f"{_MODULE}.SessionLocal", autospec=True) as mock_session_local,
        patch(f"{_MODULE}.UserRepository", autospec=True) as mock_user_repo_class,
        patch.object(settings, "raw_payload_storage", archival),
    ):
        mock_session_local.return_value.__enter__ = MagicMock(return_value=db)
        mock_session_local.return_value.__exit__ = MagicMock(return_value=None)
        mock_user_repo = mock_user_repo_class.return_value
        mock_user_repo.get.return_value = user
        mock_import.import_data_from_request.return_value = response

        process_sdk_upload(
            content=None,
            content_type="application/json",
            user_id=str(user.id),
            provider="apple",
            payload_ref=_PAYLOAD_REF,
        )

    return mock_delete


class TestTransportedPayloadCleanup:
    """With archival off the S3 object only carries the payload, so it is dropped once saved."""

    def test_deleted_when_archival_is_disabled(self, db: Session) -> None:
        mock_delete = _run_offloaded_batch(db, UserFactory(), archival="disabled")

        mock_delete.assert_called_once_with(_PAYLOAD_REF)

    def test_kept_when_archival_uses_s3(self, db: Session) -> None:
        """That same object is the archive, so deleting it would throw the archive away."""
        mock_delete = _run_offloaded_batch(db, UserFactory(), archival="s3")

        mock_delete.assert_not_called()

    def test_kept_when_archival_uses_log(self, db: Session) -> None:
        """The offload path skips the stdout write, so S3 holds the only copy."""
        mock_delete = _run_offloaded_batch(db, UserFactory(), archival="log")

        mock_delete.assert_not_called()

    def test_kept_when_the_import_fails(self, db: Session) -> None:
        """A failed batch keeps its payload so it can be diagnosed and replayed."""
        mock_delete = _run_offloaded_batch(db, UserFactory(), archival="disabled", status_code=500)

        mock_delete.assert_not_called()


class TestBatchOutcomes:
    START, END = datetime(2026, 10, 1, tzinfo=timezone.utc), datetime(2026, 10, 2, tzinfo=timezone.utc)

    def test_historical_batch_leaves_out_series_written_only_from_workouts(self) -> None:
        """weather_temperature comes from workout statistics: no end event will ever close it."""
        spans = {"heart_rate": (self.START, self.END), "workouts": (self.START, self.END)}

        outcomes = _batch_outcomes(["heart_rate", "weather_temperature"], spans, 1, 0, {}, SyncScope.HISTORICAL)

        assert [(o.data_type, o.status, o.covered_start, o.covered_end) for o in outcomes] == [
            ("heart_rate", SyncStatus.IN_PROGRESS, self.START, self.END),
            ("workouts", SyncStatus.IN_PROGRESS, self.START, self.END),
        ]

    @pytest.mark.parametrize(
        "sdk_type",
        [
            "HKCategoryTypeIdentifierCervicalMucusQuality",
            "HKCategoryTypeIdentifierHeadache",
            "HKCategoryTypeIdentifierMindfulSession",
        ],
    )
    def test_single_entry_types_are_reported_under_their_device_names(self, sdk_type: str) -> None:
        """Their end events use those names, so a type still uploading shows up as in flight."""
        spans = {sdk_type: (self.START, self.END)}

        outcomes = _batch_outcomes([], spans, 0, 0, {}, SyncScope.HISTORICAL)

        assert [(o.data_type, o.kind, o.status, o.covered_start, o.covered_end) for o in outcomes] == [
            (sdk_type, DataTypeKind.EVENT, SyncStatus.IN_PROGRESS, self.START, self.END),
        ]

    def test_live_batch_reports_every_series_it_wrote(self) -> None:
        outcomes = _batch_outcomes(["heart_rate", "weather_temperature"], {}, 0, 0, {}, SyncScope.LIVE)

        assert [(o.data_type, o.status) for o in outcomes] == [
            ("heart_rate", SyncStatus.SUCCESS),
            ("weather_temperature", SyncStatus.SUCCESS),
        ]


HEADACHE, NAUSEA, STAND_HOUR, FLOW, HEART_RATE = (
    "HKCategoryTypeIdentifierHeadache",
    "HKCategoryTypeIdentifierNausea",
    "HKCategoryTypeIdentifierAppleStandHour",
    "HKCategoryTypeIdentifierMenstrualFlow",
    "HKQuantityTypeIdentifierHeartRate",
)


def _batch(*records: tuple[str, str]) -> str:
    """A payload of (id, SDK type) records."""
    return json.dumps(
        {
            "provider": "apple",
            "sdkVersion": "1.0.0",
            "syncTimestamp": "2026-11-02T08:00:00Z",
            "data": {
                "records": [
                    {
                        "id": record_id,
                        "type": sdk_type,
                        "startDate": "2026-11-01T09:00:00Z",
                        "endDate": "2026-11-01T10:00:00Z",
                        "source": {"appId": "com.apple.health.4F2A", "deviceModel": "iPhone15,2"},
                        "value": 1,
                        "unit": "count/min" if sdk_type == HEART_RATE else None,
                    }
                    for record_id, sdk_type in records
                ]
            },
        }
    )


class TestEntryCounts:
    """New entries per SDK type, from the real importer down to the stored run."""

    @pytest.fixture(autouse=True)
    def _use_test_session(self, mocker: MockerFixture, db: Session) -> None:
        for module in (_MODULE, "app.services.sync_status_service"):
            mocker.patch(f"{module}.SessionLocal", autospec=True).return_value.__enter__.return_value = db

    @pytest.mark.parametrize("scope", [SyncScope.HISTORICAL, SyncScope.LIVE])
    def test_each_batch_reports_its_own_new_entries(self, mocker: MockerFixture, scope: SyncScope) -> None:
        record_data_types = mocker.patch(f"{_MODULE}.try_record_data_types", autospec=True)
        user = UserFactory()
        first = [("h1", HEADACHE), ("h2", HEADACHE), ("n1", NAUSEA), ("s1", STAND_HOUR), ("f1", FLOW)]
        mixed = [("h2", HEADACHE), ("h3", HEADACHE), ("n1", NAUSEA), ("s2", STAND_HOUR), ("s2", STAND_HOUR)]

        reported = []
        for records in (first, first, mixed):
            process_sdk_upload(
                content=_batch(*records),
                content_type="application/json",
                user_id=str(user.id),
                provider="apple",
                sync_session_id="export",
                sync_type=scope,
            )
            outcomes = record_data_types.call_args.args[1]
            reported.append({o.data_type: o.items_inserted for o in outcomes})

        assert reported == [
            {HEADACHE: 2, NAUSEA: 1, STAND_HOUR: 1, FLOW: 1},
            {HEADACHE: 0, NAUSEA: 0, STAND_HOUR: 0, FLOW: 0},
            {HEADACHE: 1, NAUSEA: 0, STAND_HOUR: 1},
        ]

    def test_a_stored_run_counts_every_entry_once(self, db: Session) -> None:
        user = UserFactory()
        for records in (
            [("h1", HEADACHE), ("n1", NAUSEA), ("hr1", HEART_RATE)],
            [("h1", HEADACHE), ("h2", HEADACHE)],
        ):
            result = process_sdk_upload(
                content=_batch(*records),
                content_type="application/json",
                user_id=str(user.id),
                provider="apple",
                sync_session_id="export",
                sync_type=SyncScope.HISTORICAL,
            )
            assert "entries_inserted" not in result

        run = db.query(SyncRun).filter(SyncRun.run_key == "sdk_export").one()
        rows = db.query(SyncRunDataType).filter(SyncRunDataType.run_id == run.id)
        assert {row.data_type: row.items_inserted for row in rows} == {HEADACHE: 2, NAUSEA: 1, "heart_rate": 0}
        # The run's own total is of samples, as before
        assert run.items_inserted == 1
