"""Tests for the sweep that requeues SDK batches nobody finished and purges old batch records."""

from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from app.config import settings
from app.integrations.celery.tasks.requeue_sdk_batches_task import requeue_sdk_batches
from app.models import SdkBatch
from app.schemas.enums import SdkBatchStatus
from tests.factories import UserFactory

_MODULE = "app.integrations.celery.tasks.requeue_sdk_batches_task"
_REF = "s3://bucket/raw-payloads/apple/sdk/2026-12-21/user/x.json"


@pytest.fixture
def sweep_db(mocker: MockerFixture, db: Session) -> Session:
    session_local = mocker.patch(f"{_MODULE}.SessionLocal", autospec=True)
    session_local.return_value.__enter__ = MagicMock(return_value=db)
    session_local.return_value.__exit__ = MagicMock(return_value=None)
    return db


@pytest.fixture
def mock_task(mocker: MockerFixture) -> MagicMock:
    return mocker.patch(f"{_MODULE}.process_sdk_upload", autospec=True)


def _add(db: Session, *, age: timedelta, status: SdkBatchStatus = SdkBatchStatus.RECEIVED, **values: Any) -> SdkBatch:
    batch = SdkBatch(
        id=uuid4(),
        user_id=UserFactory().id,
        provider="apple",
        status=status,
        updated_at=datetime.now(timezone.utc) - age,
        **values,
    )
    db.add(batch)
    db.flush()
    return batch


def _stale() -> timedelta:
    return timedelta(minutes=settings.sdk_batch_stale_after_minutes + 1)


class TestRequeue:
    def test_a_quiet_offloaded_batch_is_queued_again(self, sweep_db: Session, mock_task: MagicMock) -> None:
        batch = _add(sweep_db, age=_stale(), payload_ref=_REF, sync_session_id="s-1", sync_type="historical")

        result = requeue_sdk_batches()

        assert result["requeued"] == 1
        assert mock_task.delay.call_args.kwargs == {
            "content": None,
            "content_type": "application/json",
            "user_id": str(batch.user_id),
            "provider": "apple",
            "batch_id": str(batch.id),
            "payload_ref": _REF,
            "sync_session_id": "s-1",
            "sync_type": "historical",
        }
        sweep_db.refresh(batch)
        assert batch.requeues == 1
        # Claimed: the next sweep leaves it alone until it goes quiet again.
        assert batch.updated_at > datetime.now(timezone.utc) - timedelta(minutes=1)

    @pytest.mark.parametrize(
        ("age", "status", "payload_ref"),
        [
            pytest.param(timedelta(minutes=5), SdkBatchStatus.RECEIVED, _REF, id="still-fresh"),
            pytest.param(None, SdkBatchStatus.RECEIVED, None, id="inline-body"),
            pytest.param(None, SdkBatchStatus.INGESTED, _REF, id="ingested"),
            pytest.param(None, SdkBatchStatus.FAILED, _REF, id="failed"),
        ],
    )
    def test_other_batches_are_left_alone(
        self,
        sweep_db: Session,
        mock_task: MagicMock,
        age: timedelta | None,
        status: SdkBatchStatus,
        payload_ref: str | None,
    ) -> None:
        _add(sweep_db, age=age or _stale(), status=status, payload_ref=payload_ref)

        assert requeue_sdk_batches()["requeued"] == 0
        mock_task.delay.assert_not_called()

    def test_a_batch_out_of_requeues_is_marked_failed(self, sweep_db: Session, mock_task: MagicMock) -> None:
        batch = _add(
            sweep_db, age=_stale(), payload_ref=_REF, requeues=settings.sdk_batch_max_requeues, error="Exception"
        )

        requeue_sdk_batches()

        mock_task.delay.assert_not_called()
        sweep_db.refresh(batch)
        assert batch.status == SdkBatchStatus.FAILED
        assert batch.error is not None
        assert "last error: Exception" in batch.error

    def test_a_broker_failure_does_not_stop_the_sweep(self, sweep_db: Session, mock_task: MagicMock) -> None:
        _add(sweep_db, age=_stale(), payload_ref=_REF)
        _add(sweep_db, age=_stale(), payload_ref=_REF)
        mock_task.delay.side_effect = [ConnectionError("broker down"), None]

        assert requeue_sdk_batches()["requeued"] == 1


class TestPurge:
    def test_old_records_are_purged(self, sweep_db: Session, mock_task: MagicMock) -> None:
        ingested_hours = timedelta(hours=settings.sdk_batch_ingested_retention_hours)
        failed_days = timedelta(days=settings.sdk_batch_failed_retention_days)
        _add(sweep_db, age=ingested_hours + timedelta(minutes=1), status=SdkBatchStatus.INGESTED)
        new_ingested = _add(sweep_db, age=timedelta(minutes=1), status=SdkBatchStatus.INGESTED)
        _add(sweep_db, age=failed_days + timedelta(minutes=1), status=SdkBatchStatus.FAILED)
        recent_failed = _add(sweep_db, age=ingested_hours + timedelta(minutes=1), status=SdkBatchStatus.FAILED)
        _add(sweep_db, age=failed_days + timedelta(minutes=1))

        assert requeue_sdk_batches()["purged"] == 3

        assert {row.id for row in sweep_db.query(SdkBatch).all()} == {new_ingested.id, recent_failed.id}
