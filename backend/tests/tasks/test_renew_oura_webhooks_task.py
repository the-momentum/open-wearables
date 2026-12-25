"""Tests for the monthly Oura webhook renewal task."""

from unittest.mock import MagicMock, patch

import httpx
import pytest
from celery.exceptions import Retry
from pytest_mock import MockerFixture

from app.integrations.celery.tasks.renew_oura_webhooks_task import renew_oura_webhooks

TASK_MODULE = "app.integrations.celery.tasks.renew_oura_webhooks_task"
LIST_URL = "https://api.ouraring.com/v2/webhook/subscription"


def _status_error(status_code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", LIST_URL)
    return httpx.HTTPStatusError("boom", request=request, response=httpx.Response(status_code, request=request))


@pytest.fixture
def mock_service(mocker: MockerFixture) -> MagicMock:
    service = mocker.patch(f"{TASK_MODULE}.oura_webhook_service", autospec=True)
    service.is_configured.return_value = True
    return service


class TestRenewOuraWebhooks:
    def test_skips_without_oura_credentials(self, mock_service: MagicMock, mocker: MockerFixture) -> None:
        mock_service.is_configured.return_value = False

        result = renew_oura_webhooks()

        assert result == {"renewed": 0, "errors": 0, "skipped": "not_configured"}
        mock_service.renew_subscriptions.assert_not_called()

    def test_skips_when_oura_rejects_the_credentials(self, mock_service: MagicMock) -> None:
        mock_service.renew_subscriptions.side_effect = _status_error(401)

        with patch.object(renew_oura_webhooks, "retry", autospec=True, side_effect=Retry()) as mock_retry:
            result = renew_oura_webhooks()

        assert result == {"renewed": 0, "errors": 0, "skipped": "credentials_rejected"}
        mock_retry.assert_not_called()

    def test_counts_renewed_and_failed_subscriptions(self, mock_service: MagicMock) -> None:
        mock_service.renew_subscriptions.return_value = [
            {"id": "sub_1", "status": "renewed"},
            {"id": "sub_2", "status": "error", "error": "timeout"},
        ]

        result = renew_oura_webhooks()

        assert result == {"renewed": 1, "errors": 1}

    def test_retries_on_transient_oura_failure(self, mock_service: MagicMock) -> None:
        mock_service.renew_subscriptions.side_effect = _status_error(503)

        with (
            patch.object(renew_oura_webhooks, "retry", autospec=True, side_effect=Retry()) as mock_retry,
            pytest.raises(Retry),
        ):
            renew_oura_webhooks()

        mock_retry.assert_called_once()
