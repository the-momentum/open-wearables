"""Tests for SDK sync payload offload - the queue carries a reference, not the body."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session
from starlette.testclient import TestClient

from app.config import settings
from app.models import SdkBatch
from app.schemas.enums import SdkBatchStatus
from tests.factories import ApiKeyFactory, UserFactory

_USER_ID = "123e4567-e89b-12d3-a456-426614174000"
_REF = "s3://bucket/raw-payloads/apple/sdk/2026-08-26/user/x.json"
_BODY = {
    "provider": "apple",
    "sdkVersion": "1.0.0",
    "syncTimestamp": "2021-01-01T00:00:00Z",
    "data": {"records": [], "workouts": [], "sleep": []},
}


@pytest.fixture(autouse=True)
def sdk_user() -> None:
    """The endpoint records the batch against the user, so the user has to exist."""
    UserFactory(id=UUID(_USER_ID))


@pytest.fixture
def mock_task() -> Generator[MagicMock, None, None]:
    with patch("app.api.routes.v1.sdk_sync.process_sdk_upload", autospec=True) as mock:
        mock.delay.return_value = None
        yield mock


def _sync(client: TestClient, api_v1_prefix: str) -> object:
    api_key = ApiKeyFactory()
    return client.post(
        f"{api_v1_prefix}/sdk/users/{_USER_ID}/sync/",
        headers={"X-Open-Wearables-API-Key": api_key.plain_key},
        json=_BODY,
    )


class TestOffloadDisabled:
    def test_body_is_enqueued_inline(self, client: TestClient, api_v1_prefix: str, mock_task: MagicMock) -> None:
        with (
            patch.object(settings, "sdk_payload_s3_offload", False),
            patch("app.api.routes.v1.sdk_sync.store_raw_payload", autospec=True, return_value=None) as mock_archive,
            patch("app.api.routes.v1.sdk_sync.put_payload_to_s3", autospec=True) as mock_put,
        ):
            response = _sync(client, api_v1_prefix)

        assert response.status_code == 202
        mock_put.assert_not_called()
        mock_archive.assert_called_once()

        kwargs = mock_task.delay.call_args[1]
        assert kwargs["payload_ref"] is None
        assert '"provider": "apple"' in kwargs["content"]


class TestOffloadEnabled:
    def test_only_a_reference_is_enqueued(self, client: TestClient, api_v1_prefix: str, mock_task: MagicMock) -> None:
        with (
            patch.object(settings, "sdk_payload_s3_offload", True),
            patch("app.api.routes.v1.sdk_sync.store_raw_payload", autospec=True, return_value=None) as mock_archive,
            patch("app.api.routes.v1.sdk_sync.put_payload_to_s3", autospec=True, return_value=_REF),
        ):
            response = _sync(client, api_v1_prefix)

        assert response.status_code == 202
        # Transport owns the object, so the archival write is not called on top of it.
        mock_archive.assert_not_called()

        kwargs = mock_task.delay.call_args[1]
        assert kwargs["content"] is None
        assert kwargs["payload_ref"] == _REF

    def test_upload_failure_rejects_the_batch(
        self, client: TestClient, api_v1_prefix: str, mock_task: MagicMock
    ) -> None:
        """Falling back to an inline body is what fills the broker, so fail loudly instead."""
        with (
            patch.object(settings, "sdk_payload_s3_offload", True),
            patch("app.api.routes.v1.sdk_sync.put_payload_to_s3", autospec=True, return_value=None),
        ):
            response = _sync(client, api_v1_prefix)

        assert response.status_code == 503
        mock_task.delay.assert_not_called()


class TestBatchRecord:
    """The 202 goes out only once the batch is recorded, so a lost batch stays visible."""

    def _batch(self, db: Session, mock_task: MagicMock) -> SdkBatch:
        batch_id = mock_task.delay.call_args.kwargs["batch_id"]
        batch = db.get(SdkBatch, UUID(batch_id))
        assert batch is not None
        return batch

    def test_inline_batch_is_recorded_without_a_reference(
        self, client: TestClient, api_v1_prefix: str, db: Session, mock_task: MagicMock
    ) -> None:
        with (
            patch.object(settings, "sdk_payload_s3_offload", False),
            patch("app.api.routes.v1.sdk_sync.store_raw_payload", autospec=True, return_value=None),
        ):
            response = _sync(client, api_v1_prefix)

        assert response.status_code == 202
        batch = self._batch(db, mock_task)
        assert batch.status == SdkBatchStatus.RECEIVED
        assert batch.user_id == UUID(_USER_ID)
        assert batch.provider == "apple"
        assert batch.payload_ref is None

    def test_archived_inline_batch_is_recorded_with_the_archive_reference(
        self, client: TestClient, api_v1_prefix: str, db: Session, mock_task: MagicMock
    ) -> None:
        """RAW_PAYLOAD_STORAGE=s3 already stores the body, so retries and the sweep can load it from there."""
        with (
            patch.object(settings, "sdk_payload_s3_offload", False),
            patch("app.api.routes.v1.sdk_sync.store_raw_payload", autospec=True, return_value=_REF),
        ):
            response = _sync(client, api_v1_prefix)

        assert response.status_code == 202
        assert self._batch(db, mock_task).payload_ref == _REF
        kwargs = mock_task.delay.call_args.kwargs
        assert kwargs["payload_ref"] == _REF
        assert '"provider": "apple"' in kwargs["content"]

    def test_offloaded_batch_is_recorded_with_its_reference(
        self, client: TestClient, api_v1_prefix: str, db: Session, mock_task: MagicMock
    ) -> None:
        with (
            patch.object(settings, "sdk_payload_s3_offload", True),
            patch("app.api.routes.v1.sdk_sync.put_payload_to_s3", autospec=True, return_value=_REF),
        ):
            response = _sync(client, api_v1_prefix)

        assert response.status_code == 202
        assert self._batch(db, mock_task).payload_ref == _REF

    def test_unknown_user_is_rejected(
        self, client: TestClient, api_v1_prefix: str, db: Session, mock_task: MagicMock
    ) -> None:
        response = client.post(
            f"{api_v1_prefix}/sdk/users/{uuid4()}/sync/",
            headers={"X-Open-Wearables-API-Key": ApiKeyFactory().plain_key},
            json=_BODY,
        )

        assert response.status_code == 404
        mock_task.delay.assert_not_called()
        assert db.query(SdkBatch).count() == 0

    def test_stored_batch_is_accepted_when_the_broker_is_down(
        self, client: TestClient, api_v1_prefix: str, db: Session, mock_task: MagicMock
    ) -> None:
        """Body and record are stored, so the requeue sweep delivers it once the broker is back."""
        mock_task.delay.side_effect = ConnectionError("broker down")
        with (
            patch.object(settings, "sdk_payload_s3_offload", True),
            patch("app.api.routes.v1.sdk_sync.put_payload_to_s3", autospec=True, return_value=_REF),
        ):
            response = _sync(client, api_v1_prefix)

        assert response.status_code == 202
        assert self._batch(db, mock_task).status == SdkBatchStatus.RECEIVED

    def test_inline_batch_is_refused_when_the_broker_is_down(
        self, client: TestClient, api_v1_prefix: str, db: Session, mock_task: MagicMock
    ) -> None:
        """Nothing else holds the body, so the SDK has to send it again."""
        mock_task.delay.side_effect = ConnectionError("broker down")
        with (
            patch.object(settings, "sdk_payload_s3_offload", False),
            patch("app.api.routes.v1.sdk_sync.store_raw_payload", autospec=True, return_value=None),
            pytest.raises(ConnectionError),
        ):
            _sync(client, api_v1_prefix)

        assert self._batch(db, mock_task).status == SdkBatchStatus.FAILED
