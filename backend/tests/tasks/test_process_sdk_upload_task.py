"""
Tests for process_apple_upload Celery task.

Tests Apple Health data import processing with user validation.
"""

import json
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError, NoCredentialsError
from celery.exceptions import Reject, Retry
from psycopg.errors import QueryCanceled
from pytest_mock import MockerFixture
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.config import settings
from app.integrations.celery.tasks.process_sdk_upload_task import (
    INLINE_MAX_RETRIES,
    MAX_RETRY_COUNTDOWN_SECONDS,
    RETRY_BASE_SECONDS,
    _batch_outcomes,
    process_sdk_upload,
)
from app.models import DataSource, SdkBatch, SeriesSample
from app.repositories.sdk_batch_repository import BatchState, sdk_batch_repository
from app.schemas.auth import ConnectionStatus
from app.schemas.enums import SdkBatchStatus
from app.schemas.responses.upload import UploadDataResponse
from app.schemas.sync_status import DataTypeKind, SyncScope, SyncStatus
from app.services.user_connection_service import user_connection_service
from tests.factories import UserConnectionFactory, UserFactory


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
_NO_SUCH_KEY = ClientError({"Error": {"Code": "NoSuchKey"}, "ResponseMetadata": {"HTTPStatusCode": 404}}, "GetObject")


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

    def test_read_failure_propagates(self, mocker: MockerFixture, worker_db: Session) -> None:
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

    def test_neither_content_nor_reference_is_reported(self, worker_db: Session) -> None:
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

        outcomes = _batch_outcomes(["heart_rate", "weather_temperature"], spans, 1, 0, SyncScope.HISTORICAL)

        assert [(o.data_type, o.status, o.covered_start, o.covered_end) for o in outcomes] == [
            ("heart_rate", SyncStatus.IN_PROGRESS, self.START, self.END),
            ("workouts", SyncStatus.IN_PROGRESS, self.START, self.END),
        ]

    def test_reproductive_health_types_are_reported_under_their_device_names(self) -> None:
        """Their end events use those names, so a type still uploading shows up as in flight."""
        spans = {"HKCategoryTypeIdentifierCervicalMucusQuality": (self.START, self.END)}

        outcomes = _batch_outcomes([], spans, 0, 0, SyncScope.HISTORICAL)

        assert [(o.data_type, o.kind, o.status, o.covered_start, o.covered_end) for o in outcomes] == [
            (
                "HKCategoryTypeIdentifierCervicalMucusQuality",
                DataTypeKind.EVENT,
                SyncStatus.IN_PROGRESS,
                self.START,
                self.END,
            ),
        ]

    def test_live_batch_reports_every_series_it_wrote(self) -> None:
        outcomes = _batch_outcomes(["heart_rate", "weather_temperature"], {}, 0, 0, SyncScope.LIVE)

        assert [(o.data_type, o.status) for o in outcomes] == [
            ("heart_rate", SyncStatus.SUCCESS),
            ("weather_temperature", SyncStatus.SUCCESS),
        ]


def _add_batch(db: Session, user: Any, *, status: SdkBatchStatus = SdkBatchStatus.RECEIVED, **values: Any) -> SdkBatch:
    batch = SdkBatch(
        id=uuid4(),
        user_id=user.id,
        provider="apple",
        status=status,
        updated_at=datetime.now(timezone.utc),
        **values,
    )
    db.add(batch)
    db.flush()
    return batch


@pytest.fixture
def worker_db(mocker: MockerFixture, db: Session) -> Session:
    """The task opens its own sessions; route them to the test transaction."""
    session_local = mocker.patch(f"{_MODULE}.SessionLocal", autospec=True)
    session_local.return_value.__enter__ = MagicMock(return_value=db)
    session_local.return_value.__exit__ = MagicMock(return_value=None)
    return db


@pytest.fixture
def worker_request() -> Generator[None, None, None]:
    """Run the task as a worker would: not called directly, so it may retry."""
    process_sdk_upload.push_request(called_directly=False, retries=0)
    yield
    process_sdk_upload.pop_request()


def _run(batch: SdkBatch, **kwargs: Any) -> dict[str, Any]:
    return process_sdk_upload(
        content=kwargs.pop("content", "{}"),
        content_type="application/json",
        user_id=str(batch.user_id),
        provider="apple",
        batch_id=str(batch.id),
        **kwargs,
    )


class TestBatchRecord:
    """The sdk_batch row says whether the batch the API accepted made it in."""

    def test_a_saved_batch_is_marked_ingested(self, mocker: MockerFixture, worker_db: Session) -> None:
        batch = _add_batch(worker_db, UserFactory())
        mock_import = mocker.patch(f"{_MODULE}.sdk_import_service", autospec=True)
        mock_import.import_data_from_request.return_value = UploadDataResponse(status_code=200, response="ok")

        _run(batch)

        worker_db.refresh(batch)
        assert batch.status == SdkBatchStatus.INGESTED
        assert batch.error is None

    def test_a_rejected_batch_is_marked_failed(self, mocker: MockerFixture, worker_db: Session) -> None:
        batch = _add_batch(worker_db, UserFactory())
        mock_import = mocker.patch(f"{_MODULE}.sdk_import_service", autospec=True)
        mock_import.import_data_from_request.return_value = UploadDataResponse(
            status_code=400, response="Validation failed: bad envelope"
        )

        _run(batch)

        worker_db.refresh(batch)
        assert batch.status == SdkBatchStatus.FAILED
        assert batch.error == "Validation failed: bad envelope"

    def test_an_ingested_batch_is_not_processed_again(self, mocker: MockerFixture, worker_db: Session) -> None:
        """A redelivery after the payload was deleted would otherwise fail and mark it failed."""
        batch = _add_batch(worker_db, UserFactory(), status=SdkBatchStatus.INGESTED, payload_ref=_PAYLOAD_REF)
        mock_get_payload = mocker.patch(f"{_MODULE}.get_payload_from_s3", autospec=True)

        result = _run(batch, content=None, payload_ref=_PAYLOAD_REF)

        assert result["reason"] == "already_ingested"
        mock_get_payload.assert_not_called()

    def test_a_failed_batch_that_goes_in_later_is_ingested(self, mocker: MockerFixture, worker_db: Session) -> None:
        batch = _add_batch(worker_db, UserFactory(), status=SdkBatchStatus.FAILED, error="earlier")
        mock_import = mocker.patch(f"{_MODULE}.sdk_import_service", autospec=True)
        mock_import.import_data_from_request.return_value = UploadDataResponse(status_code=200, response="ok")

        _run(batch)

        worker_db.refresh(batch)
        assert batch.status == SdkBatchStatus.INGESTED

    def test_payload_is_kept_while_the_record_says_received(self, mocker: MockerFixture, worker_db: Session) -> None:
        """The sweep would requeue a batch whose record could not be updated, and needs its body for that."""
        batch = _add_batch(worker_db, UserFactory(), payload_ref=_PAYLOAD_REF)
        mocker.patch(f"{_MODULE}.get_payload_from_s3", autospec=True, return_value="{}")
        mock_import = mocker.patch(f"{_MODULE}.sdk_import_service", autospec=True)
        mock_import.import_data_from_request.return_value = UploadDataResponse(status_code=200, response="ok")
        mocker.patch(f"{_MODULE}.sdk_batch_repository.mark_ingested", side_effect=RuntimeError("db gone"))
        mock_delete = mocker.patch(f"{_MODULE}.delete_payload_from_s3", autospec=True)

        with patch.object(settings, "raw_payload_storage", "disabled"):
            _run(batch, content=None, payload_ref=_PAYLOAD_REF)

        mock_delete.assert_not_called()

    def test_a_missing_payload_of_an_ingested_batch_is_skipped(self, mocker: MockerFixture, worker_db: Session) -> None:
        """A duplicate that read the status before the first run deleted the body."""
        batch = _add_batch(worker_db, UserFactory(), payload_ref=_PAYLOAD_REF)
        mocker.patch(
            f"{_MODULE}._batch_state",
            autospec=True,
            side_effect=[BatchState(SdkBatchStatus.RECEIVED, False), BatchState(SdkBatchStatus.INGESTED, False)],
        )
        mocker.patch(f"{_MODULE}.get_payload_from_s3", autospec=True, side_effect=_NO_SUCH_KEY)
        mock_failed = mocker.patch(f"{_MODULE}.emit_sync_failed", autospec=True)

        result = _run(batch, content=None, payload_ref=_PAYLOAD_REF)

        assert result["reason"] == "already_ingested"
        mock_failed.assert_not_called()

    def test_a_missing_payload_marks_the_batch_failed_quietly(self, mocker: MockerFixture, worker_db: Session) -> None:
        batch = _add_batch(worker_db, UserFactory(), payload_ref=_PAYLOAD_REF)
        mocker.patch(f"{_MODULE}.get_payload_from_s3", autospec=True, side_effect=_NO_SUCH_KEY)
        mock_failed = mocker.patch(f"{_MODULE}.emit_sync_failed", autospec=True)

        result = _run(batch, content=None, payload_ref=_PAYLOAD_REF)

        assert result["reason"] == "missing_payload"
        mock_failed.assert_not_called()
        worker_db.refresh(batch)
        assert batch.status == SdkBatchStatus.FAILED
        assert batch.error == "missing_payload"

    def test_a_failure_after_ingest_is_not_retried(
        self, mocker: MockerFixture, worker_db: Session, worker_request: None
    ) -> None:
        """The retry would find the batch ingested and skip the rest, so it would recover nothing."""
        batch = _add_batch(worker_db, UserFactory())
        mock_import = mocker.patch(f"{_MODULE}.sdk_import_service", autospec=True)
        mock_import.import_data_from_request.return_value = UploadDataResponse(
            status_code=200, response="ok", records_saved=5
        )
        mocker.patch(f"{_MODULE}.rollup_queue.roll_up_soon", side_effect=RedisConnectionError("down"))
        mock_retry = mocker.patch.object(process_sdk_upload, "retry", autospec=True)

        _run(batch)

        mock_retry.assert_not_called()
        worker_db.refresh(batch)
        assert batch.status == SdkBatchStatus.INGESTED


class TestRetries:
    def test_a_stored_batch_is_retried_with_backoff_carrying_only_its_reference(
        self, mocker: MockerFixture, worker_db: Session, worker_request: None
    ) -> None:
        batch = _add_batch(worker_db, UserFactory(), payload_ref=_PAYLOAD_REF)
        mock_import = mocker.patch(f"{_MODULE}.sdk_import_service", autospec=True)
        mock_import.import_data_from_request.side_effect = OperationalError("SELECT 1", {}, Exception("gone"))
        mock_retry = mocker.patch.object(process_sdk_upload, "retry", autospec=True, side_effect=Retry())

        with pytest.raises(Retry):
            # Archived inline batch: the body came in the message, the retry loads it from S3.
            _run(batch, content="{}", payload_ref=_PAYLOAD_REF)

        assert mock_retry.call_args.kwargs["countdown"] == RETRY_BASE_SECONDS
        assert mock_retry.call_args.kwargs["kwargs"]["content"] is None
        assert mock_retry.call_args.kwargs["kwargs"]["payload_ref"] == _PAYLOAD_REF
        worker_db.refresh(batch)
        assert batch.status == SdkBatchStatus.RECEIVED
        assert batch.error == "Exception"

    def test_backoff_is_capped(self, mocker: MockerFixture, worker_db: Session) -> None:
        batch = _add_batch(worker_db, UserFactory(), payload_ref=_PAYLOAD_REF)
        mock_import = mocker.patch(f"{_MODULE}.sdk_import_service", autospec=True)
        mock_import.import_data_from_request.side_effect = OperationalError("SELECT 1", {}, Exception("gone"))
        mock_retry = mocker.patch.object(process_sdk_upload, "retry", autospec=True, side_effect=Retry())
        mocker.patch.object(process_sdk_upload, "max_retries", 10)

        process_sdk_upload.push_request(called_directly=False, retries=8)
        try:
            with pytest.raises(Retry):
                _run(batch, payload_ref=_PAYLOAD_REF)
        finally:
            process_sdk_upload.pop_request()

        assert mock_retry.call_args.kwargs["countdown"] == MAX_RETRY_COUNTDOWN_SECONDS

    def test_an_inline_batch_is_retried_once_right_away(
        self, mocker: MockerFixture, worker_db: Session, worker_request: None
    ) -> None:
        """A waiting retry would keep the whole body in worker memory as an ETA message."""
        batch = _add_batch(worker_db, UserFactory())
        mock_import = mocker.patch(f"{_MODULE}.sdk_import_service", autospec=True)
        mock_import.import_data_from_request.side_effect = OperationalError("SELECT 1", {}, Exception("gone"))
        mock_retry = mocker.patch.object(process_sdk_upload, "retry", autospec=True, side_effect=Retry())

        with pytest.raises(Retry):
            _run(batch, content='{"x": 1}')

        assert mock_retry.call_args.kwargs["countdown"] == 0
        assert mock_retry.call_args.kwargs["kwargs"]["content"] == '{"x": 1}'

    def test_an_inline_batch_fails_after_its_one_retry(self, mocker: MockerFixture, worker_db: Session) -> None:
        batch = _add_batch(worker_db, UserFactory())
        mock_import = mocker.patch(f"{_MODULE}.sdk_import_service", autospec=True)
        mock_import.import_data_from_request.side_effect = OperationalError("SELECT 1", {}, Exception("gone"))
        mock_retry = mocker.patch.object(process_sdk_upload, "retry", autospec=True)
        mock_failed = mocker.patch(f"{_MODULE}.emit_sync_failed", autospec=True)

        process_sdk_upload.push_request(called_directly=False, retries=INLINE_MAX_RETRIES)
        try:
            with pytest.raises(OperationalError):
                _run(batch)
        finally:
            process_sdk_upload.pop_request()

        mock_retry.assert_not_called()
        mock_failed.assert_called_once()
        worker_db.refresh(batch)
        assert batch.status == SdkBatchStatus.FAILED

    def test_a_stored_batch_out_of_retries_is_left_to_the_sweep(
        self, mocker: MockerFixture, worker_db: Session
    ) -> None:
        """An outage longer than the retry schedule must not fail a batch whose body is still in S3."""
        batch = _add_batch(worker_db, UserFactory(), payload_ref=_PAYLOAD_REF)
        mocker.patch(f"{_MODULE}.get_payload_from_s3", autospec=True, return_value="{}")
        mock_import = mocker.patch(f"{_MODULE}.sdk_import_service", autospec=True)
        mock_import.import_data_from_request.side_effect = OperationalError("SELECT 1", {}, Exception("gone"))
        mock_retry = mocker.patch.object(process_sdk_upload, "retry", autospec=True)
        mock_failed = mocker.patch(f"{_MODULE}.emit_sync_failed", autospec=True)

        process_sdk_upload.push_request(called_directly=False, retries=process_sdk_upload.max_retries)
        try:
            with pytest.raises(OperationalError):
                _run(batch, content=None, payload_ref=_PAYLOAD_REF)
        finally:
            process_sdk_upload.pop_request()

        mock_retry.assert_not_called()
        mock_failed.assert_not_called()
        worker_db.refresh(batch)
        assert batch.status == SdkBatchStatus.RECEIVED
        claimed = sdk_batch_repository.claim_stale(
            worker_db, datetime.now(timezone.utc) + timedelta(minutes=1), limit=10, max_requeues=3
        )
        assert [c.batch_id for c in claimed.claimed] == [batch.id]

    def test_a_statement_timeout_is_retried(
        self, mocker: MockerFixture, worker_db: Session, worker_request: None
    ) -> None:
        batch = _add_batch(worker_db, UserFactory(), payload_ref=_PAYLOAD_REF)
        mocker.patch(f"{_MODULE}.get_payload_from_s3", autospec=True, return_value="{}")
        mock_import = mocker.patch(f"{_MODULE}.sdk_import_service", autospec=True)
        mock_import.import_data_from_request.side_effect = OperationalError(
            "SELECT 1", {}, QueryCanceled("canceling statement due to statement timeout")
        )
        mock_retry = mocker.patch.object(process_sdk_upload, "retry", autospec=True, side_effect=Retry())

        with pytest.raises(Retry):
            _run(batch, content=None, payload_ref=_PAYLOAD_REF)

        mock_retry.assert_called_once()
        worker_db.refresh(batch)
        assert batch.status == SdkBatchStatus.RECEIVED

    def test_the_task_acks_early(self) -> None:
        """sdk_sync runs on a threads pool: a late ack would redeliver a worker-killing batch with no limit."""
        assert not process_sdk_upload.acks_late

    def test_a_bug_is_not_retried(self, mocker: MockerFixture, worker_db: Session, worker_request: None) -> None:
        """The same input fails the same way on every attempt."""
        batch = _add_batch(worker_db, UserFactory())
        mock_import = mocker.patch(f"{_MODULE}.sdk_import_service", autospec=True)
        mock_import.import_data_from_request.side_effect = KeyError("x")
        mock_retry = mocker.patch.object(process_sdk_upload, "retry", autospec=True)

        with pytest.raises(KeyError):
            _run(batch)

        mock_retry.assert_not_called()
        worker_db.refresh(batch)
        assert batch.status == SdkBatchStatus.FAILED

    def test_a_retry_does_not_report_the_run_as_started_again(self, mocker: MockerFixture, worker_db: Session) -> None:
        batch = _add_batch(worker_db, UserFactory())
        mock_import = mocker.patch(f"{_MODULE}.sdk_import_service", autospec=True)
        mock_import.import_data_from_request.return_value = UploadDataResponse(status_code=200, response="ok")
        mock_started = mocker.patch(f"{_MODULE}.emit_sync_started", autospec=True)

        process_sdk_upload.push_request(called_directly=False, retries=1)
        try:
            _run(batch)
        finally:
            process_sdk_upload.pop_request()

        mock_started.assert_not_called()

    def test_an_inline_batch_whose_retry_cannot_be_queued_is_reported_failed(
        self, mocker: MockerFixture, worker_db: Session, worker_request: None
    ) -> None:
        """Celery rejects a task whose retry it can't publish, which would end it without a trace."""
        batch = _add_batch(worker_db, UserFactory())
        mock_import = mocker.patch(f"{_MODULE}.sdk_import_service", autospec=True)
        mock_import.import_data_from_request.side_effect = RedisConnectionError("gone")
        mocker.patch.object(process_sdk_upload, "retry", autospec=True, side_effect=Reject("broker", requeue=False))
        mock_failed = mocker.patch(f"{_MODULE}.emit_sync_failed", autospec=True)

        with pytest.raises(RedisConnectionError):
            _run(batch)

        mock_failed.assert_called_once()
        worker_db.refresh(batch)
        assert batch.status == SdkBatchStatus.FAILED

    def test_a_stored_batch_survives_a_worker_without_s3_settings(
        self, mocker: MockerFixture, worker_db: Session, worker_request: None
    ) -> None:
        batch = _add_batch(worker_db, UserFactory(), payload_ref=_PAYLOAD_REF)
        mocker.patch("app.services.raw_payload_storage._s3_client", None)
        mock_retry = mocker.patch.object(process_sdk_upload, "retry", autospec=True, side_effect=Retry())

        with pytest.raises(Retry):
            _run(batch, content=None, payload_ref=_PAYLOAD_REF)

        mock_retry.assert_called_once()
        worker_db.refresh(batch)
        assert batch.status == SdkBatchStatus.RECEIVED

    def test_a_stored_batch_whose_retry_cannot_be_queued_is_left_to_the_sweep(
        self, mocker: MockerFixture, worker_db: Session, worker_request: None
    ) -> None:
        batch = _add_batch(worker_db, UserFactory(), payload_ref=_PAYLOAD_REF)
        mocker.patch(f"{_MODULE}.get_payload_from_s3", autospec=True, side_effect=NoCredentialsError())
        mocker.patch.object(process_sdk_upload, "retry", autospec=True, side_effect=Reject("broker", requeue=False))
        mock_failed = mocker.patch(f"{_MODULE}.emit_sync_failed", autospec=True)

        with pytest.raises(NoCredentialsError):
            _run(batch, content=None, payload_ref=_PAYLOAD_REF)

        mock_failed.assert_not_called()
        worker_db.refresh(batch)
        assert batch.status == SdkBatchStatus.RECEIVED

    def test_a_stored_batch_without_a_record_is_reported_failed(
        self, mocker: MockerFixture, worker_db: Session
    ) -> None:
        """Queued by an API older than the records: the sweep can't see it, so nobody would requeue it."""
        mocker.patch(f"{_MODULE}.get_payload_from_s3", autospec=True, side_effect=NoCredentialsError())
        mock_failed = mocker.patch(f"{_MODULE}.emit_sync_failed", autospec=True)

        process_sdk_upload.push_request(called_directly=False, retries=process_sdk_upload.max_retries)
        try:
            with pytest.raises(NoCredentialsError):
                process_sdk_upload(
                    content=None,
                    content_type="application/json",
                    user_id=str(UserFactory().id),
                    provider="apple",
                    batch_id=str(uuid4()),
                    payload_ref=_PAYLOAD_REF,
                )
        finally:
            process_sdk_upload.pop_request()

        mock_failed.assert_called_once()


_DAY = "2026-12-15"


def _heart_rate(readings: dict[str, float], *, replace_day: bool = False) -> str:
    """An upload of the day's readings by time, optionally replacing all the day holds."""
    data: dict[str, Any] = {
        "records": [
            {
                "id": f"{at}-{value}",
                "type": "HKQuantityTypeIdentifierHeartRate",
                "startDate": f"{_DAY}T{at}:00Z",
                "endDate": f"{_DAY}T{at}:00Z",
                "zoneOffset": "+00:00",
                "source": {"appId": "com.apple.health", "deviceModel": "Watch7,1", "deviceType": "watch"},
                "value": value,
                "unit": "count/min",
            }
            for at, value in readings.items()
        ]
    }
    if replace_day:
        data["replaceRanges"] = [
            {
                "type": "HKQuantityTypeIdentifierHeartRate",
                "start": f"{_DAY}T00:00:00Z",
                "end": "2026-12-16T00:00:00Z",
            }
        ]
    return json.dumps({"provider": "apple", "sdkVersion": "1.0.0", "syncTimestamp": f"{_DAY}T12:00:00Z", "data": data})


def _workout_distance(value: float) -> str:
    """A workout whose distance the backend keeps as a sample at the workout's end."""
    workout = {
        "id": str(uuid4()),
        "type": "running",
        "startDate": f"{_DAY}T08:00:00Z",
        "endDate": f"{_DAY}T09:00:00Z",
        "zoneOffset": "+00:00",
        "source": {"appId": "com.apple.health", "deviceModel": "Watch7,1", "deviceType": "watch"},
        "values": [{"type": "totalDistance", "value": value, "unit": "m"}],
    }
    return json.dumps(
        {
            "provider": "apple",
            "sdkVersion": "1.0.0",
            "syncTimestamp": f"{_DAY}T12:00:00Z",
            "data": {"workouts": [workout]},
        }
    )


def _stored_heart_rate(db: Session, user: Any) -> dict[str, float]:
    rows = (
        db.query(SeriesSample.recorded_at, SeriesSample.value)
        .join(DataSource, SeriesSample.data_source_id == DataSource.id)
        .filter(DataSource.user_id == user.id)
    )
    return {at.astimezone(timezone.utc).strftime("%H:%M"): float(value) for at, value in rows}


class TestLateBatch:
    """An older batch that runs after a newer one, as a retry or a requeue does, keeps what the newer one wrote."""

    @pytest.fixture
    def batches(self, worker_db: Session) -> tuple[Any, SdkBatch, SdkBatch]:
        user = UserFactory()
        now = datetime.now(timezone.utc)
        older = _add_batch(worker_db, user, created_at=now - timedelta(minutes=2))
        newer = _add_batch(worker_db, user, created_at=now - timedelta(minutes=1))
        return user, older, newer

    def test_a_replaced_day_keeps_the_newer_samples(
        self, worker_db: Session, batches: tuple[Any, SdkBatch, SdkBatch]
    ) -> None:
        user, older, newer = batches
        _run(newer, content=_heart_rate({"08:00": 65, "09:00": 70, "10:00": 80}))

        _run(older, content=_heart_rate({"08:00": 60, "07:00": 55}, replace_day=True))

        assert _stored_heart_rate(worker_db, user) == {"07:00": 55, "08:00": 65, "09:00": 70, "10:00": 80}

    def test_samples_a_newer_batch_deleted_stay_deleted(
        self, worker_db: Session, batches: tuple[Any, SdkBatch, SdkBatch]
    ) -> None:
        user, older, newer = batches
        _run(newer, content=_heart_rate({"08:00": 65}, replace_day=True))

        _run(older, content=_heart_rate({"08:00": 60, "12:00": 90}))

        assert _stored_heart_rate(worker_db, user) == {"08:00": 65}

    def test_a_late_batch_still_replaces_what_no_newer_one_wrote(
        self, worker_db: Session, batches: tuple[Any, SdkBatch, SdkBatch]
    ) -> None:
        user, older, newer = batches
        stale = _add_batch(worker_db, user, created_at=datetime.now(timezone.utc) - timedelta(hours=1))
        _run(stale, content=_heart_rate({"06:00": 50, "08:30": 55, "08:45": 56, "20:00": 99}))
        _run(newer, content=_heart_rate({"08:00": 65, "09:00": 70}))

        _run(older, content=_heart_rate({"06:00": 51, "08:30": 66, "09:00": 1}, replace_day=True))

        assert _stored_heart_rate(worker_db, user) == {"06:00": 51, "08:00": 65, "08:30": 66, "09:00": 70}

    def test_in_order_a_batch_overwrites_the_earlier_one(
        self, worker_db: Session, batches: tuple[Any, SdkBatch, SdkBatch]
    ) -> None:
        user, older, newer = batches
        _run(older, content=_heart_rate({"08:00": 60, "09:00": 70}))

        _run(newer, content=_heart_rate({"08:00": 65}, replace_day=True))

        assert _stored_heart_rate(worker_db, user) == {"08:00": 65}

    def test_workout_samples_keep_their_order_too(
        self, worker_db: Session, batches: tuple[Any, SdkBatch, SdkBatch]
    ) -> None:
        user, older, newer = batches
        _run(newer, content=_workout_distance(300))

        _run(older, content=_workout_distance(100))

        values = {
            float(value)
            for (value,) in worker_db.query(SeriesSample.value)
            .join(DataSource, SeriesSample.data_source_id == DataSource.id)
            .filter(DataSource.user_id == user.id)
        }
        assert values == {300}

    def test_writes_are_recorded_under_the_source_that_holds_them(
        self, worker_db: Session, batches: tuple[Any, SdkBatch, SdkBatch]
    ) -> None:
        """A sample without a device model joins its app's only source. The next sample's new device ends that, so
        matching the sources a second time would put the first one elsewhere."""
        user, _, newer = batches
        # Models of apps other than Apple's own are ignored, as they name the relaying iPhone
        own_app = "com.apple.health.0A1B2C3D"
        first = _heart_rate({"06:00": 50}).replace("com.apple.health", own_app)
        _run(_add_batch(worker_db, user), content=first)
        upload = json.loads(_heart_rate({"08:00": 65, "09:00": 70}).replace("com.apple.health", own_app))
        del upload["data"]["records"][0]["source"]["deviceModel"]
        upload["data"]["records"][1]["source"]["deviceModel"] = "Watch8,2"

        _run(newer, content=json.dumps(upload))

        worker_db.refresh(newer)
        assert newer.written is not None
        stored = worker_db.query(SeriesSample.data_source_id).filter(
            SeriesSample.recorded_at >= datetime(2026, 12, 15, 8, tzinfo=timezone.utc)
        )
        recorded = set(newer.written["samples"]["heart_rate"])
        assert len(recorded) == 2
        assert recorded == {str(source_id) for (source_id,) in stored}

    def test_writes_are_recorded_only_while_an_older_batch_is_open(
        self, worker_db: Session, batches: tuple[Any, SdkBatch, SdkBatch]
    ) -> None:
        _, older, newer = batches
        _run(older, content=_heart_rate({"08:00": 60}))
        _run(newer, content=_heart_rate({"08:00": 65}))

        worker_db.refresh(older)
        worker_db.refresh(newer)
        assert older.written is None
        assert newer.written is None


class TestBatchAfterDisconnect:
    def test_a_purge_while_the_body_loads_stops_the_batch(self, mocker: MockerFixture, worker_db: Session) -> None:
        user = UserFactory()
        UserConnectionFactory(user=user, provider="apple")
        batch = _add_batch(worker_db, user, payload_ref=_PAYLOAD_REF)

        def load(ref: str) -> str:
            user_connection_service.purge_provider_data(worker_db, user.id, "apple")
            return _heart_rate({"08:00": 60})

        mocker.patch(f"{_MODULE}.get_payload_from_s3", autospec=True, side_effect=load)
        mocker.patch(f"{_MODULE}.delete_payload_from_s3", autospec=True)
        mock_started = mocker.patch(f"{_MODULE}.emit_sync_started", autospec=True)
        mock_cancelled = mocker.patch(f"{_MODULE}.emit_sync_cancelled", autospec=True)

        assert _run(batch, content=None, payload_ref=_PAYLOAD_REF)["reason"] == "discarded"
        mock_started.assert_not_called()
        mock_cancelled.assert_called_once()

        assert _stored_heart_rate(worker_db, user) == {}
        connection = user_connection_service.get_connection(worker_db, user.id, "apple")
        assert connection is not None
        assert connection.status == ConnectionStatus.REVOKED
        worker_db.refresh(batch)
        assert batch.status == SdkBatchStatus.DISCARDED

    def test_a_duplicate_delivery_does_not_bring_purged_data_back(
        self, mocker: MockerFixture, worker_db: Session
    ) -> None:
        """The other delivery goes in, and the user deletes the data, while this one loads the body."""
        user = UserFactory()
        UserConnectionFactory(user=user, provider="apple")
        batch = _add_batch(worker_db, user, payload_ref=_PAYLOAD_REF)

        def load(ref: str) -> str:
            sdk_batch_repository.mark_ingested(worker_db, batch.id)
            user_connection_service.purge_provider_data(worker_db, user.id, "apple")
            return _heart_rate({"08:00": 60})

        mocker.patch(f"{_MODULE}.get_payload_from_s3", autospec=True, side_effect=load)

        assert _run(batch, content=None, payload_ref=_PAYLOAD_REF)["reason"] == "already_ingested"

        assert _stored_heart_rate(worker_db, user) == {}
        connection = user_connection_service.get_connection(worker_db, user.id, "apple")
        assert connection is not None
        assert connection.status == ConnectionStatus.REVOKED

    def test_an_unreadable_state_stops_the_batch(
        self, mocker: MockerFixture, worker_db: Session, worker_request: None
    ) -> None:
        """Going on without it could bring back data the user deleted."""
        batch = _add_batch(worker_db, UserFactory(), payload_ref=_PAYLOAD_REF)
        mocker.patch(f"{_MODULE}._batch_state", autospec=True, side_effect=OperationalError("SELECT", {}, Exception()))
        mock_import = mocker.patch(f"{_MODULE}.sdk_import_service", autospec=True)
        mocker.patch.object(process_sdk_upload, "retry", autospec=True, side_effect=Retry())

        with pytest.raises(Retry):
            _run(batch, content=None, payload_ref=_PAYLOAD_REF)

        mock_import.import_data_from_request.assert_not_called()

    def test_deleted_data_does_not_come_back(self, worker_db: Session) -> None:
        user = UserFactory()
        UserConnectionFactory(user=user, provider="apple")
        batch = _add_batch(worker_db, user)
        failed = _add_batch(worker_db, user, status=SdkBatchStatus.FAILED)
        user_connection_service.purge_provider_data(worker_db, user.id, "apple")

        assert _run(batch, content=_heart_rate({"08:00": 60}))["reason"] == "discarded"
        assert _run(failed, content=_heart_rate({"08:00": 60}))["reason"] == "discarded"

        assert _stored_heart_rate(worker_db, user) == {}
        connection = user_connection_service.get_connection(worker_db, user.id, "apple")
        assert connection is not None
        assert connection.status == ConnectionStatus.REVOKED

    def test_a_batch_sent_before_the_sign_out_goes_in_without_reconnecting(self, worker_db: Session) -> None:
        """The API acknowledged it, so the device won't send it again."""
        user = UserFactory()
        UserConnectionFactory(user=user, provider="apple")
        batch = _add_batch(worker_db, user)
        user_connection_service.disconnect(worker_db, user.id, "apple")

        _run(batch, content=_heart_rate({"08:00": 60}))

        assert _stored_heart_rate(worker_db, user) == {"08:00": 60}
        connection = user_connection_service.get_connection(worker_db, user.id, "apple")
        assert connection is not None
        assert connection.status == ConnectionStatus.REVOKED

    def test_a_batch_sent_after_the_sign_out_reconnects(self, worker_db: Session) -> None:
        user = UserFactory()
        UserConnectionFactory(user=user, provider="apple")
        user_connection_service.disconnect(worker_db, user.id, "apple")

        _run(_add_batch(worker_db, user), content=_heart_rate({"08:00": 60}))

        connection = user_connection_service.get_connection(worker_db, user.id, "apple")
        assert connection is not None
        assert connection.status == ConnectionStatus.ACTIVE
