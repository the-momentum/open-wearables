"""Polar webhook writes must survive the Celery session and accept a single-day response.

The webhook task closes its session without committing, so anything the handler
writes is discarded unless the handler commits. The continuous heart rate webhook
also fetches one day (``{polar_user, date, heart_rate_samples}``), while the
``heart_rates`` wrapper only exists on the date-range endpoint used by polling.
"""

from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from app.models import DataSource, HealthScore, SeriesSample
from app.schemas.providers.polar import PolarWebhookEventType
from app.services.providers.polar.data_247 import Polar247Data
from app.services.providers.polar.strategy import PolarStrategy
from app.services.providers.polar.webhook_handler import PolarWebhookHandler
from app.utils.exceptions import ReauthRequiredError
from tests.factories import UserConnectionFactory, UserFactory

POLAR_USER_ID = "475"
ENDPOINT = "/v3/users/continuous-heart-rate/2026-09-10"

# Response of GET /v3/users/continuous-heart-rate/{date}: a single day, no wrapper.
DAY_RESPONSE: dict[str, Any] = {
    "polar_user": "https://www.polaraccesslink/v3/users/475",
    "date": "2026-09-10",
    "heart_rate_samples": [
        {"heart_rate": 59, "sample_time": "04:34:00"},
        {"heart_rate": 62, "sample_time": "04:40:00"},
    ],
}


def _polar_samples(db: Session, user_id: Any) -> list[SeriesSample]:
    return (
        db.query(SeriesSample)
        .join(DataSource, DataSource.id == SeriesSample.data_source_id)
        .filter(DataSource.user_id == user_id, DataSource.provider == "polar")
        .all()
    )


def test_continuous_hr_webhook_saves_the_single_day_response(db: Session) -> None:
    user = UserFactory()
    data_247 = PolarStrategy().data_247
    assert isinstance(data_247, Polar247Data)

    with patch.object(Polar247Data, "_make_api_request", autospec=True, return_value=DAY_RESPONSE):
        saved = data_247.fetch_and_save_from_webhook(
            db, UUID(str(user.id)), PolarWebhookEventType.CONTINUOUS_HEART_RATE, ENDPOINT
        )

    assert saved == {"continuous_hr": 2}
    assert len(_polar_samples(db, user.id)) == 2


def test_physical_information_webhook_saves_weight_and_vo2max(db: Session) -> None:
    user = UserFactory()
    data_247 = PolarStrategy().data_247
    assert isinstance(data_247, Polar247Data)
    physical_info = {"weight": 70.5, "vo2_max": 50, "modified": "2026-09-10T08:00:00Z"}

    with patch.object(Polar247Data, "_make_api_request", autospec=True, return_value=physical_info):
        saved = data_247.fetch_and_save_from_webhook(
            db, UUID(str(user.id)), PolarWebhookEventType.PHYSICAL_INFORMATION, "/v3/users/physical-info"
        )

    assert saved == {"physical_info": 2}
    assert len(_polar_samples(db, user.id)) == 2


def _webhook_payload() -> dict[str, Any]:
    return {
        "event": "CONTINUOUS_HEART_RATE",
        "user_id": int(POLAR_USER_ID),
        "date": "2026-09-10",
        "url": f"https://www.polaraccesslink.com{ENDPOINT}",
    }


def test_process_payload_commits_after_saving(db: Session) -> None:
    """The task closes the session without committing, so the handler has to."""
    user = UserFactory()
    UserConnectionFactory(user_id=user.id, provider="polar", provider_user_id=POLAR_USER_ID)
    handler = PolarStrategy().webhooks
    assert isinstance(handler, PolarWebhookHandler)

    events: list[str] = []
    original_fetch = Polar247Data.fetch_and_save_from_webhook
    original_commit = db.commit

    def recording_fetch(self: Polar247Data, *args: Any, **kwargs: Any) -> dict[str, int]:
        saved = original_fetch(self, *args, **kwargs)
        events.append("saved")
        return saved

    def recording_commit() -> None:
        events.append("commit")
        original_commit()

    with (
        patch.object(Polar247Data, "_make_api_request", autospec=True, return_value=DAY_RESPONSE),
        patch.object(Polar247Data, "fetch_and_save_from_webhook", recording_fetch),
        patch.object(db, "commit", recording_commit),
    ):
        result = handler.process_payload(db, _webhook_payload(), "test-trace")

    assert result["status"] == "accepted", result
    assert "commit" in events[events.index("saved") :], events


def test_process_payload_rolls_back_on_error(db: Session) -> None:
    user = UserFactory()
    UserConnectionFactory(user_id=user.id, provider="polar", provider_user_id=POLAR_USER_ID)
    handler = PolarStrategy().webhooks
    assert isinstance(handler, PolarWebhookHandler)

    rolled_back: list[str] = []

    with (
        patch.object(Polar247Data, "fetch_and_save_from_webhook", autospec=True, side_effect=RuntimeError("boom")),
        patch.object(db, "rollback", lambda: rolled_back.append("rollback")),
    ):
        result = handler.process_payload(db, _webhook_payload(), "test-trace")

    assert result["status"] == "error"
    assert rolled_back == ["rollback"]


def test_process_payload_passes_a_dead_grant_to_the_task(db: Session) -> None:
    """The push task fails the delivery without a retry; caught here it went to Sentry instead."""
    user = UserFactory()
    UserConnectionFactory(user_id=user.id, provider="polar", provider_user_id=POLAR_USER_ID)
    handler = PolarStrategy().webhooks
    assert isinstance(handler, PolarWebhookHandler)
    dead_grant = ReauthRequiredError("polar", UUID(str(user.id)), "reconnection required")

    with (
        patch.object(Polar247Data, "fetch_and_save_from_webhook", autospec=True, side_effect=dead_grant),
        pytest.raises(ReauthRequiredError),
    ):
        handler.process_payload(db, _webhook_payload(), "test-trace")


def test_activity_summary_webhook_requests_activity_zones(db: Session) -> None:
    user = UserFactory()
    data_247 = PolarStrategy().data_247
    assert isinstance(data_247, Polar247Data)

    with patch.object(Polar247Data, "_make_api_request", autospec=True, return_value={}) as request:
        data_247.fetch_and_save_from_webhook(
            db, UUID(str(user.id)), PolarWebhookEventType.ACTIVITY_SUMMARY, "/v3/users/activities/2026-09-10"
        )

    assert request.call_args.kwargs["params"] == {"activity_zones": "true"}


@pytest.mark.parametrize(
    ("event", "path", "item"),
    [
        (
            "SLEEP_WISE_ALERTNESS",
            "/v3/users/sleepwise/alertness/date",
            {
                "grade": 7.5,
                "grade_type": "GRADE_TYPE_PRIMARY",
                "period_start_time": "2026-09-10T05:00:00",
                "period_end_time": "2026-09-10T21:00:00",
            },
        ),
        (
            "SLEEP_WISE_CIRCADIAN_BEDTIME",
            "/v3/users/sleepwise/circadian-bedtime/date",
            {
                "quality": "CIRCADIAN_BEDTIME_QUALITY_CLEARLY_RECOGNIZABLE",
                "period_start_time": "2026-09-10T21:00:00",
                "period_end_time": "2026-09-11T05:00:00",
            },
        ),
    ],
)
def test_sleepwise_webhook_fetches_the_url_with_its_date_range(
    db: Session, event: str, path: str, item: dict[str, Any]
) -> None:
    """The SleepWise URL points at a /date endpoint that needs its from/to query, and answers with a list."""
    user = UserFactory()
    UserConnectionFactory(user=user, provider="polar", provider_user_id=POLAR_USER_ID)
    handler = PolarStrategy().webhooks
    assert isinstance(handler, PolarWebhookHandler)
    payload = {
        "event": event,
        "user_id": int(POLAR_USER_ID),
        "from": "2026-09-09",
        "to": "2026-09-11",
        "url": f"https://www.polaraccesslink.com{path}?from=2026-09-09&to=2026-09-11",
    }

    with patch.object(Polar247Data, "_make_api_request", autospec=True, return_value=[item]) as request:
        result = handler.process_payload(db, payload, "test-trace")

    assert result["status"] == "accepted", result
    assert request.call_args.args[3] == path
    assert request.call_args.kwargs["params"] == {"from": "2026-09-09", "to": "2026-09-11"}
    assert db.query(HealthScore).filter(HealthScore.user_id == user.id).count() == 1
