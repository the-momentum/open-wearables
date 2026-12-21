"""Tests for the outgoing webhooks subsystem.

Covers:
- WebhookEventType enum (#717)
- webhook_emit helpers (#719, #721)
- emit_webhook_event Celery task
- outgoing_webhooks API router (#722-726)
"""

import re
from collections.abc import Generator
from datetime import datetime, timezone
from typing import Any
from unittest.mock import DEFAULT, MagicMock, create_autospec, patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from kombu.exceptions import EncodeError
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session
from svix.api import (
    Endpoint,
    EndpointOut,
    EventType,
    EventTypeOut,
    ListResponseEndpointOut,
    ListResponseEventTypeOut,
    ListResponseMessageAttemptOut,
    Message,
    MessageOut,
    Svix,
)

from app.integrations.celery.tasks.emit_webhook_event_task import emit_webhook_event
from app.models import Developer
from app.schemas.enums import SeriesType
from app.schemas.model_crud.activities import TimeSeriesSampleCreate
from app.schemas.sync_status import SyncRunContext, SyncScope, SyncSource
from app.schemas.webhooks.event_types import EVENT_TYPE_DESCRIPTIONS, WebhookEventType
from app.services.outgoing_webhooks import svix as svix_service
from app.services.outgoing_webhooks.events import (
    SVIX_MAX_SAMPLES_PER_EVENT,
    _dispatch,
    on_connection_created,
    on_connection_revoked,
    on_sleep_created,
    on_sync_completed,
    on_sync_data_type_finished,
    on_timeseries_batch_saved,
    on_workout_created,
)
from app.services.timeseries_service import timeseries_service
from app.utils.context import sync_run_context
from app.utils.security import create_access_token
from tests.factories import DeveloperFactory, UserFactory

# Svix eventId charset: colons/plus signs from ISO 8601 timestamps must not survive.
_SVIX_ID_SAFE_RE = re.compile(r"^[a-zA-Z0-9\-_.]+$")

_NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _endpoint_out(endpoint_id: str, **fields: Any) -> EndpointOut:
    defaults: dict[str, Any] = {"url": "https://example.com/wh", "description": "", "metadata": {}}
    return EndpointOut(id=endpoint_id, created_at=_NOW, updated_at=_NOW, **(defaults | fields))


def _message(message_id: str) -> MessageOut:
    return MessageOut(id=message_id, event_type="workout.created", payload={}, timestamp=_NOW)


def _svix_client() -> MagicMock:
    """A Svix client mock; its API groups are properties, which autospec does not follow."""
    client = create_autospec(Svix, instance=True)
    client.endpoint = create_autospec(Endpoint, instance=True)
    client.event_type = create_autospec(EventType, instance=True)
    client.message = create_autospec(Message, instance=True)
    return client


# ---------------------------------------------------------------------------
# WebhookEventType enum
# ---------------------------------------------------------------------------


class TestWebhookEventTypes:
    def test_all_event_types_have_descriptions(self) -> None:
        for evt in WebhookEventType:
            assert evt in EVENT_TYPE_DESCRIPTIONS, f"Missing description for {evt}"

    def test_values_follow_convention(self) -> None:
        for evt in WebhookEventType:
            assert "." in evt.value, f"{evt} should follow resource.action convention"


# ---------------------------------------------------------------------------
# webhook_emit helpers (unit, no Celery/Redis required)
# ---------------------------------------------------------------------------


class TestWebhookEmit:
    @pytest.fixture(autouse=True)
    def _webhooks_enabled(self) -> Generator[None, None, None]:
        # Dispatch only fires when webhooks are enabled; these tests assert it does.
        with patch("app.services.outgoing_webhooks.svix.is_enabled", autospec=True, return_value=True):
            yield

    def test_on_workout_created_dispatches(self, mocker: MockerFixture) -> None:
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        uid = uuid4()
        rid = uuid4()
        on_workout_created(
            record_id=rid,
            user_id=uid,
            provider="garmin",
            device="Forerunner 255",
            workout_type="RUNNING",
            start_time="2026-01-01T00:00:00",
            end_time="2026-01-01T01:00:00",
            zone_offset="+01:00",
            duration_seconds=3600,
            calories_kcal=450.0,
            distance_meters=10000.0,
            avg_heart_rate_bpm=155,
            max_heart_rate_bpm=178,
            elevation_gain_meters=120.0,
            avg_pace_sec_per_km=360,
        )
        mock_task.send_task.assert_called_once()
        args = mock_task.send_task.call_args
        assert args.kwargs["args"][0] == "workout.created"
        assert args.kwargs["args"][1]["data"]["source"]["provider"] == "garmin"
        assert args.kwargs["args"][1]["data"]["calories_kcal"] == 450.0
        assert args.kwargs["args"][1]["data"]["distance_meters"] == 10000.0
        assert args.kwargs["args"][1]["data"]["avg_heart_rate_bpm"] == 155

    def test_on_sleep_created_dispatches(self, mocker: MockerFixture) -> None:
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        uid = uuid4()
        rid = uuid4()
        on_sleep_created(
            record_id=rid,
            user_id=uid,
            provider="oura",
            device="Oura Ring Gen3",
            start_time="2026-01-01T22:00:00",
            end_time="2026-01-02T06:00:00",
            zone_offset=None,
            duration_seconds=28800,
            efficiency_percent=85.0,
            stages={"deep_minutes": 90, "rem_minutes": 60, "light_minutes": 120, "awake_minutes": 10},
            is_nap=False,
            source_app="oura",
            device_type="ring",
            sleep_duration_seconds=27000,
            sleep_stage_intervals=[
                {"stage": "light", "start_time": "2026-01-01T22:00:00", "end_time": "2026-01-01T22:30:00"}
            ],
        )
        mock_task.send_task.assert_called_once()
        args = mock_task.send_task.call_args
        assert args.kwargs["args"][0] == "sleep.created"
        assert args.kwargs["args"][1]["data"]["efficiency_percent"] == 85.0
        assert args.kwargs["args"][1]["data"]["stages"]["deep_minutes"] == 90
        assert args.kwargs["args"][1]["data"]["sleep_duration_seconds"] == 27000
        assert args.kwargs["args"][1]["data"]["sleep_stage_intervals"][0]["stage"] == "light"
        assert args.kwargs["args"][1]["data"]["source"]["source"] == "oura"
        assert args.kwargs["args"][1]["data"]["source"]["device_type"] == "ring"
        assert args.kwargs["args"][1]["data"]["source"]["device_name"] == "Oura Ring Gen3"

    def test_on_timeseries_batch_saved_dispatches(self, mocker: MockerFixture) -> None:
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        uid = uuid4()
        samples = [
            {
                "timestamp": "2026-04-16T06:00:00+00:00",
                "zone_offset": "+00:00",
                "type": "heart_rate",
                "value": 62.0,
                "unit": "bpm",
                "source": {"provider": "garmin", "device": "Forerunner 255"},
            },
            {
                "timestamp": "2026-04-16T06:05:00+00:00",
                "zone_offset": "+00:00",
                "type": "heart_rate",
                "value": 65.0,
                "unit": "bpm",
                "source": {"provider": "garmin", "device": "Forerunner 255"},
            },
        ]
        on_timeseries_batch_saved(
            user_id=uid,
            provider="garmin",
            series_type="heart_rate",
            sample_count=2,
            start_time="2026-04-16T06:00:00+00:00",
            end_time="2026-04-16T06:05:00+00:00",
            samples=samples,
        )
        mock_task.send_task.assert_called()
        assert mock_task.send_task.call_count == 2
        calls = {c.kwargs["args"][0] for c in mock_task.send_task.call_args_list}
        assert "heart_rate.created" in calls
        assert "series.heart_rate.created" in calls
        # validate payload on the group event
        group_call = next(c for c in mock_task.send_task.call_args_list if c.kwargs["args"][0] == "heart_rate.created")
        args = group_call
        data = args.kwargs["args"][1]["data"]
        assert data["start_time"] == "2026-04-16T06:00:00+00:00"
        assert data["end_time"] == "2026-04-16T06:05:00+00:00"
        assert len(data["samples"]) == 2
        assert data["samples"][0]["value"] == 62.0
        assert data["samples"][1]["value"] == 65.0
        assert "chunk_index" not in data

    def test_on_timeseries_batch_saved_without_samples(self, mocker: MockerFixture) -> None:
        """Backward-compatible call without samples still dispatches correctly."""
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        uid = uuid4()
        on_timeseries_batch_saved(
            user_id=uid,
            provider="garmin",
            series_type="heart_rate",
            sample_count=100,
        )
        assert mock_task.send_task.call_count == 2
        calls = {c.kwargs["args"][0] for c in mock_task.send_task.call_args_list}
        assert "heart_rate.created" in calls
        assert "series.heart_rate.created" in calls
        group_call = next(c for c in mock_task.send_task.call_args_list if c.kwargs["args"][0] == "heart_rate.created")
        data = group_call.kwargs["args"][1]["data"]
        assert data["samples"] == []
        assert data["sample_count"] == 100

    def test_on_timeseries_batch_saved_chunks_large_payload(self, mocker: MockerFixture) -> None:
        """Batches exceeding SVIX_MAX_SAMPLES_PER_EVENT are split into chunk events."""
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        uid = uuid4()
        large_samples = [
            {
                "timestamp": f"2026-04-16T{i // 3600:02d}:{(i % 3600) // 60:02d}:{i % 60:02d}+00:00",
                "zone_offset": "+00:00",
                "type": "heart_rate",
                "value": float(60 + i % 40),
                "unit": "bpm",
                "source": {"provider": "garmin", "device": None},
            }
            for i in range(SVIX_MAX_SAMPLES_PER_EVENT + 10)
        ]
        on_timeseries_batch_saved(
            user_id=uid,
            provider="garmin",
            series_type="heart_rate",
            sample_count=len(large_samples),
            start_time=large_samples[0]["timestamp"],
            end_time=large_samples[-1]["timestamp"],
            samples=large_samples,
        )
        # 2 chunks × 2 event types (group + granular) = 4 calls
        assert mock_task.send_task.call_count == 4
        group_calls = [c for c in mock_task.send_task.call_args_list if c.kwargs["args"][0] == "heart_rate.created"]
        assert len(group_calls) == 2
        first_data = group_calls[0].kwargs["args"][1]["data"]
        second_data = group_calls[1].kwargs["args"][1]["data"]
        assert first_data["chunk_index"] == 0
        assert first_data["total_chunks"] == 2
        assert second_data["chunk_index"] == 1
        assert second_data["total_chunks"] == 2
        assert len(first_data["samples"]) == SVIX_MAX_SAMPLES_PER_EVENT
        assert len(second_data["samples"]) == 10
        # sample_count reflects the full batch in every chunk
        assert first_data["sample_count"] == len(large_samples)
        assert second_data["sample_count"] == len(large_samples)

    def test_on_timeseries_skips_unmapped_series_type(self, mocker: MockerFixture) -> None:
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        uid = uuid4()
        on_timeseries_batch_saved(
            user_id=uid,
            provider="polar",
            series_type="unknown_type_xyz",
            sample_count=5,
        )
        mock_task.send_task.assert_not_called()

    def test_on_connection_created_dispatches(self, mocker: MockerFixture) -> None:
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        uid = uuid4()
        cid = uuid4()
        on_connection_created(
            user_id=uid,
            provider="garmin",
            connection_id=cid,
            connected_at="2026-01-01T12:00:00+00:00",
        )
        mock_task.send_task.assert_called_once()
        args = mock_task.send_task.call_args
        assert args.kwargs["args"][0] == "connection.created"
        assert args.kwargs["args"][1]["data"]["provider"] == "garmin"
        assert args.kwargs["args"][1]["data"]["connection_id"] == str(cid)
        # connected_at's colons/offset must not leak into the Svix event_id
        assert _SVIX_ID_SAFE_RE.match(args.kwargs["kwargs"]["idempotency_key"])

    def test_on_connection_revoked_dispatches(self, mocker: MockerFixture) -> None:
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        uid = uuid4()
        cid = uuid4()
        on_connection_revoked(
            user_id=uid,
            provider="garmin",
            connection_id=cid,
            reason="refresh_failed",
            revoked_at="2026-01-01T12:00:00.123456+00:00",
        )
        mock_task.send_task.assert_called_once()
        args = mock_task.send_task.call_args
        assert args.kwargs["args"][0] == "connection.revoked"
        assert args.kwargs["args"][1]["data"]["provider"] == "garmin"
        assert args.kwargs["args"][1]["data"]["reason"] == "refresh_failed"
        # revoked_at is an isoformat() timestamp - colons/offset must be sanitized
        idempotency_key = args.kwargs["kwargs"]["idempotency_key"]
        assert _SVIX_ID_SAFE_RE.match(idempotency_key)
        assert ":" not in idempotency_key
        assert "+" not in idempotency_key

    def test_dispatch_swallows_broker_error(self) -> None:
        """_dispatch silently drops the event when Celery is unreachable."""

        with patch(
            "app.services.outgoing_webhooks.events.celery_app",
            autospec=True,
        ) as mock_task:
            mock_task.send_task.side_effect = ConnectionError("Redis not available")
            # Should NOT raise
            _dispatch("workout.created", {"type": "workout.created", "data": {}})

    def test_dispatch_skipped_when_webhooks_disabled(self) -> None:
        """With OUTGOING_WEBHOOKS_ENABLED off, nothing is enqueued."""
        with (
            patch("app.services.outgoing_webhooks.svix.is_enabled", return_value=False),
            patch("app.services.outgoing_webhooks.events.celery_app", autospec=True) as mock_task,
        ):
            on_connection_created(
                user_id=uuid4(),
                provider="garmin",
                connection_id=uuid4(),
                connected_at="2026-01-01T12:00:00+00:00",
            )
            mock_task.send_task.assert_not_called()


# ---------------------------------------------------------------------------
# emit_webhook_event Celery task (unit, Svix mocked)
# ---------------------------------------------------------------------------


class TestEmitWebhookEventTask:
    def test_sends_to_all_developers(self, mocker: MockerFixture) -> None:
        mock_dev_service = mocker.patch(
            "app.integrations.celery.tasks.emit_webhook_event_task.developer_service", autospec=True
        )
        mock_svix = mocker.patch("app.integrations.celery.tasks.emit_webhook_event_task.svix_service", autospec=True)
        dev1 = Developer(id=uuid4(), email="dev1@test.com")
        dev2 = Developer(id=uuid4(), email="dev2@test.com")
        mock_dev_service.crud.get_all.return_value = [dev1, dev2]
        mock_svix.send.return_value = _message("msg_123")

        result = emit_webhook_event(
            "workout.created",
            {"type": "workout.created", "data": {}},
        )

        assert result["sent"] == 2
        assert mock_svix.ensure_application.call_count == 2
        assert mock_svix.send.call_count == 2


# ---------------------------------------------------------------------------
# Outgoing webhooks API (#722-726)
# ---------------------------------------------------------------------------


class TestOutgoingWebhooksAPI:
    """Test the /api/v1/webhooks/* endpoints.

    Svix is fully mocked — these are integration tests for the FastAPI
    router, not the Svix server.
    """

    @pytest.fixture(autouse=True)
    def mock_svix(self) -> Any:
        """Mock svix_webhook_service to avoid needing a real Svix server."""
        with patch("app.api.routes.v1.outgoing_webhooks.svix_service", autospec=True) as m:
            m.is_enabled.return_value = True
            m.ensure_application.return_value = "app_uid_123"
            m.user_id_from_endpoint.return_value = None
            m.event_types = svix_service.event_types  # calls no Svix server
            yield m

    def test_list_event_types(self, client: TestClient) -> None:
        resp = client.get("/api/v1/webhooks/event-types")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == len(WebhookEventType)
        names = {e["name"] for e in data}
        assert "workout.created" in names
        assert "sleep.created" in names

    def test_extension_event_types_are_listed(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            "app.services.outgoing_webhooks.svix.collect_webhook_event_types",
            lambda: {"my_extension.thing.created": "A thing was created."},
        )

        data = client.get("/api/v1/webhooks/event-types").json()

        assert data[-1] == {
            "name": "my_extension.thing.created",
            "description": "A thing was created.",
            "child_events": None,
        }
        assert len(data) == len(WebhookEventType) + 1

    def test_create_endpoint(
        self,
        client: TestClient,
        db: Session,
        mock_svix: MagicMock,
    ) -> None:
        developer = DeveloperFactory()

        token = create_access_token(developer.id)

        ep_out = _endpoint_out("ep_123", url="https://example.com/wh", description="test")
        mock_svix.create_endpoint.return_value = ep_out

        resp = client.post(
            "/api/v1/webhooks/endpoints",
            json={"url": "https://example.com/wh", "description": "test"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["id"] == "ep_123"
        assert data["url"] == "https://example.com/wh"

    def test_list_endpoints(
        self,
        client: TestClient,
        db: Session,
        mock_svix: MagicMock,
    ) -> None:
        developer = DeveloperFactory()

        token = create_access_token(developer.id)

        mock_svix.iter_endpoints.return_value = [
            _endpoint_out("ep_1", url="https://a.com/wh", description="a"),
            _endpoint_out("ep_2", url="https://b.com/wh", description="b", event_types=["workout.created"]),
        ]

        resp = client.get(
            "/api/v1/webhooks/endpoints",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200
        assert len(resp.json()) == 2

    def test_delete_endpoint(
        self,
        client: TestClient,
        db: Session,
        mock_svix: MagicMock,
    ) -> None:
        developer = DeveloperFactory()

        token = create_access_token(developer.id)

        resp = client.delete(
            "/api/v1/webhooks/endpoints/ep_123",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 204
        mock_svix.delete_endpoint.assert_called_once()

    def test_get_endpoint_secret(
        self,
        client: TestClient,
        db: Session,
        mock_svix: MagicMock,
    ) -> None:
        developer = DeveloperFactory()

        token = create_access_token(developer.id)

        mock_svix.get_endpoint_secret.return_value = "whsec_test_secret_key"

        resp = client.get(
            "/api/v1/webhooks/endpoints/ep_123/secret",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200
        assert resp.json()["key"] == "whsec_test_secret_key"

    def test_send_test_event(
        self,
        client: TestClient,
        db: Session,
        mock_svix: MagicMock,
    ) -> None:
        developer = DeveloperFactory()

        token = create_access_token(developer.id)

        mock_svix.send_test_message.return_value = _message("msg_test_1")

        resp = client.post(
            "/api/v1/webhooks/endpoints/ep_123/test",
            headers={"Authorization": f"Bearer {token}"},
            json={"event_type": "workout.created"},
        )
        assert resp.status_code == 200
        assert "message_id" in resp.json()

    def test_endpoints_require_auth(self, client: TestClient) -> None:
        resp = client.get("/api/v1/webhooks/endpoints")
        assert resp.status_code == 401

    def test_svix_disabled_returns_503(
        self,
        client: TestClient,
        db: Session,
        mock_svix: MagicMock,
    ) -> None:
        developer = DeveloperFactory()

        token = create_access_token(developer.id)

        mock_svix.is_enabled.return_value = False

        resp = client.get(
            "/api/v1/webhooks/endpoints",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 503


# ---------------------------------------------------------------------------
# svix_service.create_endpoint / patch_endpoint — filter_types translation
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_client() -> Generator[MagicMock, None, None]:
    mock = _svix_client()
    with patch("app.services.outgoing_webhooks.svix._client", mock):
        yield mock


class TestSvixFilterTypesHandling:
    """Svix rejects an empty `filter_types` list outright ("eventTypes can't
    be empty, it must have at least one item"), so an empty selection must be
    translated to omitting the key (create) or an explicit null (patch)
    before it reaches the Svix client — never sent through as [].
    """

    @pytest.mark.parametrize("filter_types", [None, []])
    def test_create_endpoint_omits_filter_types_when_empty(
        self, mock_client: MagicMock, filter_types: list[str] | None
    ) -> None:
        svix_service.create_endpoint("app_1", "https://example.com/wh", filter_types=filter_types)

        sent = mock_client.endpoint.create.call_args.args[1]
        assert "event_types" not in sent.model_fields_set

    def test_create_endpoint_includes_filter_types_when_populated(self, mock_client: MagicMock) -> None:
        svix_service.create_endpoint("app_1", "https://example.com/wh", filter_types=["workout.created"])

        sent = mock_client.endpoint.create.call_args.args[1]
        assert sent.event_types == ["workout.created"]

    def test_patch_endpoint_leaves_filter_types_untouched_when_not_provided(self, mock_client: MagicMock) -> None:
        svix_service.patch_endpoint("app_1", "ep_1", filter_types=None)

        sent = mock_client.endpoint.patch.call_args.args[2]
        assert "event_types" not in sent.model_fields_set

    def test_patch_endpoint_clears_filter_types_with_explicit_null(self, mock_client: MagicMock) -> None:
        svix_service.patch_endpoint("app_1", "ep_1", filter_types=[])

        sent = mock_client.endpoint.patch.call_args.args[2]
        assert "event_types" in sent.model_fields_set
        assert sent.event_types is None

    def test_patch_endpoint_sets_filter_types_when_populated(self, mock_client: MagicMock) -> None:
        svix_service.patch_endpoint("app_1", "ep_1", filter_types=["sleep.created"])

        sent = mock_client.endpoint.patch.call_args.args[2]
        assert sent.event_types == ["sleep.created"]


class TestSvixDeliveryContent:
    """Svix SDK v2 defaults with_content to false, which empties the message payload
    and the attempt response body shown in the delivery log."""

    def test_get_message_requests_payload(self, mock_client: MagicMock) -> None:
        svix_service.get_message("app_1", "msg_1")

        assert mock_client.message.get.call_args.args[2].with_content is True

    def test_list_attempts_requests_response_body(self, client: TestClient, db: Session) -> None:
        token = create_access_token(DeveloperFactory().id)
        with patch("app.api.routes.v1.outgoing_webhooks.svix_service", autospec=True) as svix:
            svix.list_message_attempts.return_value = ListResponseMessageAttemptOut(data=[], done=True, iterator=None)

            resp = client.get(
                "/api/v1/webhooks/endpoints/ep_1/attempts",
                headers={"Authorization": f"Bearer {token}"},
            )

        assert resp.status_code == 200
        assert svix.list_message_attempts.call_args.args[2].with_content is True


class TestSvixPayloadRetention:
    """Svix keeps payloads for 90 days unless told otherwise; payloads are health data."""

    def test_send_sets_payload_retention(self, mock_client: MagicMock) -> None:
        with patch.object(svix_service.settings, "outgoing_webhook_payload_retention_days", 12):
            svix_service.send("workout.created", "app_1", {"type": "workout.created"})

        assert mock_client.message.create.call_args.args[1].payload_retention_period == 12

    def test_send_test_message_sets_payload_retention(self, mock_client: MagicMock) -> None:
        mock_client.endpoint.get.return_value = _endpoint_out("ep_1")
        with patch.object(svix_service.settings, "outgoing_webhook_payload_retention_days", 12):
            svix_service.send_test_message("app_1", "ep_1", "workout.created")

        assert mock_client.message.create.call_args.args[1].payload_retention_period == 12


# ---------------------------------------------------------------------------
# PATCH /endpoints/{id} — clearing semantics, pinned against regressions
# ---------------------------------------------------------------------------


class TestUpdateEndpointClearingContract:
    """The two fields clear differently, and both conventions are public API.

    `filter_types`: an empty list clears; an omitted field or an explicit null
    leaves the current filter alone.
    `user_id`: an explicit null clears; an omitted field leaves the scope alone.

    The asymmetry is deliberate — external clients already depend on a null
    `filter_types` being a no-op, so it must never become a second clearing
    signal.  These tests fail if anyone "harmonises" the two.
    """

    @pytest.fixture(autouse=True)
    def mock_svix(self) -> Any:
        with patch("app.api.routes.v1.outgoing_webhooks.svix_service", autospec=True) as m:
            m.is_enabled.return_value = True
            m.ensure_application.return_value = "app_uid_123"
            m.user_id_from_endpoint.return_value = None
            m.patch_endpoint.return_value = _endpoint_out("ep_123")
            yield m

    def _patch(self, client: TestClient, body: dict[str, Any]) -> Any:
        token = create_access_token(DeveloperFactory().id)
        resp = client.patch(
            "/api/v1/webhooks/endpoints/ep_123",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200
        return resp

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            ({"description": "only the label"}, None),
            ({"filter_types": None}, None),
            ({"filter_types": []}, []),
            ({"filter_types": ["workout.created"]}, ["workout.created"]),
        ],
        ids=["omitted", "explicit-null", "empty-list", "populated"],
    )
    def test_filter_types_reaches_the_service_verbatim(
        self,
        client: TestClient,
        db: Session,
        mock_svix: MagicMock,
        body: dict[str, Any],
        expected: list[str] | None,
    ) -> None:
        self._patch(client, body)

        assert mock_svix.patch_endpoint.call_args.kwargs["filter_types"] == expected

    def test_explicit_null_user_id_clears_the_user_scope(
        self, client: TestClient, db: Session, mock_svix: MagicMock
    ) -> None:
        self._patch(client, {"user_id": None})

        assert mock_svix.patch_endpoint.call_args.kwargs["clear_user_id"] is True

    def test_omitted_user_id_leaves_the_user_scope_untouched(
        self, client: TestClient, db: Session, mock_svix: MagicMock
    ) -> None:
        self._patch(client, {"description": "only the label"})

        assert mock_svix.patch_endpoint.call_args.kwargs["clear_user_id"] is False


# ---------------------------------------------------------------------------
# Run provenance on data events (issue #1495)
# ---------------------------------------------------------------------------


class TestSyncDataTypePayload:
    @pytest.fixture(autouse=True)
    def _webhooks_enabled(self) -> Generator[None, None, None]:
        with patch("app.services.outgoing_webhooks.svix.is_enabled", autospec=True, return_value=True):
            yield

    def test_separates_what_the_run_wrote_from_what_is_held(self, mocker: MockerFixture) -> None:
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        on_sync_data_type_finished(
            user_id=uuid4(),
            provider="apple",
            source="sdk",
            scope="historical",
            run_id="sdk_abc",
            data_type="heart_rate",
            kind="series",
            status="success",
            succeeded=True,
            reported_records=41230,
            items_inserted=41230,
            covered_start="2024-01-01T00:00:00+00:00",
            covered_end="2024-03-31T23:59:00+00:00",
            coverage_start="2019-03-14T06:00:00+00:00",
            coverage_end="2024-03-31T23:59:00+00:00",
        )

        data = mock_task.send_task.call_args.kwargs["args"][1]["data"]
        assert data["items_reported"] == 41230
        assert data["written"] == {"start": "2024-01-01T00:00:00+00:00", "end": "2024-03-31T23:59:00+00:00"}
        assert data["coverage"] == {"start": "2019-03-14T06:00:00+00:00", "end": "2024-03-31T23:59:00+00:00"}

    def test_a_failed_type_without_data_has_no_spans(self, mocker: MockerFixture) -> None:
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        on_sync_data_type_finished(
            user_id=uuid4(),
            provider="apple",
            source="sdk",
            scope="historical",
            run_id="sdk_abc",
            data_type="sleep",
            kind="event",
            status="failed",
            succeeded=False,
            error_code="authorization_denied",
        )

        data = mock_task.send_task.call_args.kwargs["args"][1]["data"]
        assert (data["written"], data["coverage"]) == (None, None)


# ---------------------------------------------------------------------------
# Run window on sync.completed (issue #2188)
# ---------------------------------------------------------------------------


class TestSyncCompletedPayload:
    @pytest.fixture(autouse=True)
    def _webhooks_enabled(self) -> Generator[None, None, None]:
        with patch("app.services.outgoing_webhooks.svix.is_enabled", autospec=True, return_value=True):
            yield

    def test_carries_the_window_the_run_covered(self, mocker: MockerFixture) -> None:
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        on_sync_completed(
            user_id=uuid4(),
            provider="oura",
            source="pull",
            run_id="pull_abc",
            status="success",
            window_start="2026-12-01T00:00:00+00:00",
            window_end="2026-12-08T00:00:00+00:00",
        )

        data = mock_task.send_task.call_args.kwargs["args"][1]["data"]
        assert data["window"] == {"start": "2026-12-01T00:00:00+00:00", "end": "2026-12-08T00:00:00+00:00"}

    def test_a_run_without_a_window_keeps_the_payload_shape(self, mocker: MockerFixture) -> None:
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        on_sync_completed(user_id=uuid4(), provider="oura", source="webhook", run_id="wh_abc", status="success")

        data = mock_task.send_task.call_args.kwargs["args"][1]["data"]
        assert data["window"] is None


class TestDataEventSyncProvenance:
    """Data events carry the run that produced them, so a backfill is distinguishable."""

    @pytest.fixture(autouse=True)
    def _webhooks_enabled(self) -> Generator[None, None, None]:
        with patch("app.services.outgoing_webhooks.svix.is_enabled", autospec=True, return_value=True):
            yield

    @staticmethod
    def _sample(timestamp: str) -> dict:
        return {
            "timestamp": timestamp,
            "zone_offset": "+00:00",
            "type": "heart_rate",
            "value": 62.0,
            "unit": "bpm",
            "source": {"provider": "garmin", "device": "Forerunner 255"},
        }

    def test_timeseries_payload_carries_the_run(self, mocker: MockerFixture) -> None:
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        on_timeseries_batch_saved(
            user_id=uuid4(),
            provider="garmin",
            series_type="heart_rate",
            sample_count=1,
            samples=[self._sample("2026-04-16T06:00:00+00:00")],
            sync={"run_id": "pull_abc", "source": "backfill", "scope": "historical"},
        )

        data = mock_task.send_task.call_args_list[0].kwargs["args"][1]["data"]
        assert data["sync"] == {"run_id": "pull_abc", "source": "backfill", "scope": "historical"}

    def test_every_chunk_of_a_split_batch_carries_the_run(self, mocker: MockerFixture) -> None:
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        sync = {"run_id": "sdk_abc", "source": "sdk", "scope": "historical"}
        on_timeseries_batch_saved(
            user_id=uuid4(),
            provider="apple",
            series_type="heart_rate",
            sample_count=SVIX_MAX_SAMPLES_PER_EVENT + 1,
            samples=[self._sample("2026-04-16T06:00:00+00:00")] * (SVIX_MAX_SAMPLES_PER_EVENT + 1),
            sync=sync,
        )

        payloads = [c.kwargs["args"][1]["data"] for c in mock_task.send_task.call_args_list]
        assert len(payloads) > 2  # split into chunks, two events each
        assert all(p["sync"] == sync for p in payloads)
        assert {p["chunk_index"] for p in payloads} == {0, 1}

    def test_payload_says_null_when_no_run_owns_the_write(self, mocker: MockerFixture) -> None:
        """Seed data and linked-account fan-out write without a run of their own."""
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        on_timeseries_batch_saved(
            user_id=uuid4(),
            provider="garmin",
            series_type="heart_rate",
            sample_count=1,
            samples=[self._sample("2026-04-16T06:00:00+00:00")],
        )

        assert mock_task.send_task.call_args_list[0].kwargs["args"][1]["data"]["sync"] is None

    def test_bulk_create_samples_captures_the_context_for_the_emit_thread(self, db: Session) -> None:
        """The emit runs in a thread, which a ContextVar does not reach on its own."""
        user = UserFactory()
        db.commit()
        captured: list[tuple] = []

        with (
            patch("app.services.timeseries_service.svix_service.is_enabled", return_value=True),
            patch("app.services.timeseries_service.threading.Thread", autospec=True) as thread,
        ):
            thread.side_effect = lambda target, args, daemon: captured.append(args) or DEFAULT
            with sync_run_context(
                SyncRunContext(run_id="pull_abc", source=SyncSource.BACKFILL, scope=SyncScope.HISTORICAL)
            ):
                timeseries_service.bulk_create_samples(
                    db,
                    [
                        TimeSeriesSampleCreate(
                            user_id=user.id,
                            source="garmin",
                            provider="garmin",
                            recorded_at=datetime(2026, 4, 16, 6, 0, tzinfo=timezone.utc),
                            value=62,
                            series_type=SeriesType.heart_rate,
                        )
                    ],
                )
                db.commit()

        assert captured, "webhook thread was never started"
        assert captured[0][1] == {
            "run_id": "pull_abc",
            "source": "backfill",
            "scope": "historical",
        }


class TestTimeseriesIdempotencyKey:
    """Two runs writing the same window must not collapse into one delivered event."""

    @pytest.fixture(autouse=True)
    def _webhooks_enabled(self) -> Generator[None, None, None]:
        with patch("app.services.outgoing_webhooks.svix.is_enabled", autospec=True, return_value=True):
            yield

    @staticmethod
    def _keys(mock_task: MagicMock) -> list[str]:
        return [c.kwargs["kwargs"]["idempotency_key"] for c in mock_task.send_task.call_args_list]

    def _emit(self, mock_task: MagicMock, uid: UUID, sync: dict | None) -> list[str]:
        mock_task.send_task.reset_mock()
        on_timeseries_batch_saved(
            user_id=uid,
            provider="garmin",
            series_type="heart_rate",
            sample_count=1,
            start_time="2019-03-14T06:00:00+00:00",
            end_time="2019-03-14T06:05:00+00:00",
            samples=[],
            sync=sync,
        )
        return self._keys(mock_task)

    def test_separate_runs_over_the_same_window_get_distinct_keys(self, mocker: MockerFixture) -> None:
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        uid = uuid4()
        backfill = self._emit(mock_task, uid, {"run_id": "backfill_1", "source": "backfill", "scope": "historical"})
        live = self._emit(mock_task, uid, {"run_id": "pull_2", "source": "pull", "scope": "live"})

        assert set(backfill).isdisjoint(live)

    def test_the_same_run_re_emitting_still_dedupes(self, mocker: MockerFixture) -> None:
        """A retried task must not deliver the batch twice."""
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        uid = uuid4()
        sync = {"run_id": "backfill_1", "source": "backfill", "scope": "historical"}

        assert self._emit(mock_task, uid, sync) == self._emit(mock_task, uid, sync)

    def test_writes_without_a_run_keep_the_original_key_format(self, mocker: MockerFixture) -> None:
        mock_task = mocker.patch("app.services.outgoing_webhooks.events.celery_app", autospec=True)
        uid = uuid4()

        keys = self._emit(mock_task, uid, None)

        expected = f"timeseries.{uid}.garmin.heart_rate.2019-03-14T06_00_00_00_00.2019-03-14T06_05_00_00_00"
        assert keys == [f"{expected}.heart_rate.created", f"{expected}.series.heart_rate.created"]


class TestIterEndpoints:
    """Svix lists endpoints a page at a time; the walk must reach every page and stop."""

    @pytest.fixture
    def svix_client(self) -> Generator[MagicMock, None, None]:
        client = _svix_client()
        with patch("app.services.outgoing_webhooks.svix._client", client):
            yield client

    @staticmethod
    def _endpoint(n: int) -> EndpointOut:
        return _endpoint_out(f"ep_{n}")

    def test_follows_the_iterator_across_pages(self, svix_client: MagicMock) -> None:
        svix_client.endpoint.list.side_effect = [
            ListResponseEndpointOut(data=[self._endpoint(1), self._endpoint(2)], done=False, iterator="it_1"),
            ListResponseEndpointOut(data=[self._endpoint(3)], done=True, iterator=None),
        ]

        endpoints = list(svix_service.iter_endpoints("app_1"))

        assert [ep.id for ep in endpoints] == ["ep_1", "ep_2", "ep_3"]
        assert [c.args[1].iterator for c in svix_client.endpoint.list.call_args_list] == [None, "it_1"]

    def test_raises_on_a_repeated_iterator_instead_of_looping(self, svix_client: MagicMock) -> None:
        svix_client.endpoint.list.return_value = ListResponseEndpointOut(data=[], done=False, iterator="it_1")

        with pytest.raises(RuntimeError, match="same iterator twice while listing endpoints of app app_1"):
            list(svix_service.iter_endpoints("app_1"))


# conftest replaces register_event_types for every test; this is the real one.
_register_event_types = svix_service.register_event_types


def _event_types(registered: list[WebhookEventType]) -> list[EventTypeOut]:
    """Svix event types as already registered, with their current descriptions."""
    return [
        EventTypeOut(
            name=evt.value,
            description=EVENT_TYPE_DESCRIPTIONS.get(evt, ""),
            deprecated=False,
            created_at=_NOW,
            updated_at=_NOW,
        )
        for evt in registered
    ]


def test_event_type_sync_reads_every_page_before_deciding_what_to_create() -> None:
    registered = list(WebhookEventType)
    client = _svix_client()
    client.event_type.list.side_effect = [
        ListResponseEventTypeOut(data=_event_types(registered[:10]), done=False, iterator="it_1"),
        ListResponseEventTypeOut(data=_event_types(registered[10:]), done=True, iterator=None),
    ]

    with patch("app.services.outgoing_webhooks.svix._client", client):
        assert _register_event_types() is True

    assert [c.args[0].iterator for c in client.event_type.list.call_args_list] == [None, "it_1"]
    client.event_type.create.assert_not_called()
    client.event_type.patch.assert_not_called()


def test_event_type_sync_registers_the_extensions_types() -> None:
    client = _svix_client()
    client.event_type.list.return_value = ListResponseEventTypeOut(
        data=_event_types(list(WebhookEventType)), done=True, iterator=None
    )

    with (
        patch("app.services.outgoing_webhooks.svix._client", client),
        patch(
            "app.services.outgoing_webhooks.svix.collect_webhook_event_types",
            autospec=True,
            return_value={"my_extension.thing.created": "A thing was created."},
        ),
    ):
        assert _register_event_types() is True

    client.event_type.patch.assert_not_called()
    [created] = [c.args[0] for c in client.event_type.create.call_args_list]
    assert (created.name, created.description) == ("my_extension.thing.created", "A thing was created.")


def test_dispatch_logs_an_unserializable_payload_as_an_error_and_does_not_raise() -> None:
    with (
        patch("app.services.outgoing_webhooks.events.svix_service.is_enabled", autospec=True, return_value=True),
        patch("app.services.outgoing_webhooks.events.celery_app", autospec=True) as celery_app,
        patch("app.services.outgoing_webhooks.events.logger", autospec=True) as logger,
    ):
        celery_app.send_task.side_effect = EncodeError("not JSON")

        _dispatch("my_extension.thing.created", {"type": "my_extension.thing.created", "data": {"ids": {1, 2}}})

    logger.error.assert_called_once()
    assert logger.error.call_args.args[0] == "Webhook event payload can't be serialized"
    logger.warning.assert_not_called()
