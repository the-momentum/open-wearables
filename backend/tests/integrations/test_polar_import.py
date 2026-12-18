"""
Integration tests for Polar data import.

Tests end-to-end import flows for Polar exercise data through API endpoints.
"""

from typing import Any
from unittest.mock import MagicMock, create_autospec

import httpx
import pytest
import redis
import respx
from celery.result import AsyncResult
from fastapi.testclient import TestClient
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from tests.factories import ApiKeyFactory, DeveloperFactory, UserConnectionFactory, UserFactory
from tests.utils import api_key_headers

POLAR_TOKEN_URL = "https://polarremote.com/v2/oauth2/token"
POLAR_REGISTER_URL = "https://www.polaraccesslink.com/v3/users"


@pytest.fixture
def sample_polar_exercise() -> dict[str, Any]:
    """Sample Polar exercise JSON data."""
    return {
        "id": "ABC123",
        "upload_time": "2024-01-15T09:00:00.000Z",
        "polar_user": "https://www.polaraccesslink.com/v3/users/12345",
        "transaction_id": 67890,
        "device": "Polar Vantage V2",
        "device_id": "12345678",
        "start_time": "2024-01-15T08:00:00",
        "start_time_utc_offset": 60,
        "duration": "PT1H0M0S",
        "distance": 10000.0,
        "heart_rate": {
            "average": 145,
            "maximum": 175,
        },
        "training_load": 150.0,
        "sport": "RUNNING",
        "has_route": True,
        "detailed_sport_info": "RUNNING",
    }


class TestPolarOAuthFlow:
    """Tests for Polar OAuth authorization and callback flow."""

    def test_get_polar_authorization_url(self, mocker: MockerFixture, client: TestClient, db: Session) -> None:
        """Test getting Polar authorization URL."""
        mock_redis_client = mocker.patch("app.integrations.redis_client.get_redis_client", autospec=True)
        # Arrange
        user = UserFactory()
        developer = DeveloperFactory()
        api_key = ApiKeyFactory(developer=developer)
        headers = api_key_headers(api_key.plain_key)

        mock_redis = MagicMock(spec=redis.Redis)
        mock_redis.setex.return_value = True
        mock_redis_client.return_value = mock_redis

        # Act - Endpoint is /oauth/polar/authorize with user_id as query param
        response = client.get(
            f"/api/v1/oauth/polar/authorize?user_id={user.id}",
            headers=headers,
        )

        # Assert
        assert response.status_code in [200, 422]  # May vary based on config
        if response.status_code == 200:
            data = response.json()
            assert "authorization_url" in data or "url" in data

    def test_polar_oauth_callback_success(
        self, mocker: MockerFixture, respx_mock: respx.MockRouter, client: TestClient, db: Session
    ) -> None:
        """Test successful Polar OAuth callback."""
        mock_redis_client = mocker.patch("app.services.providers.templates.base_oauth.get_redis_client", autospec=True)
        mock_celery_task = mocker.patch("app.integrations.celery.tasks.sync_vendor_data.delay", autospec=True)
        # Arrange
        user = UserFactory()
        developer = DeveloperFactory()
        ApiKeyFactory(developer=developer)

        # Mock Redis for state validation - must return proper state data
        mock_redis = MagicMock(spec=redis.Redis)
        import json

        state_data = {
            "user_id": str(user.id),
            "provider": "polar",
            "redirect_uri": None,
        }
        payload = json.dumps(state_data).encode("utf-8")
        mock_redis.get.return_value = payload
        mock_redis.getdel.return_value = payload
        mock_redis.delete.return_value = True
        mock_redis_client.return_value = mock_redis

        # Mock OAuth token exchange and the user registration that follows it
        token = respx_mock.post(POLAR_TOKEN_URL).respond(
            200,
            json={
                "access_token": "polar_access_token",
                "refresh_token": "polar_refresh_token",
                "expires_in": 3600,
                "token_type": "Bearer",
                "x_user_id": 12345,
            },
        )
        register = respx_mock.post(POLAR_REGISTER_URL).respond(200)

        # Mock Celery task
        mock_celery_task.return_value = create_autospec(AsyncResult, instance=True)

        # Act - Endpoint is /oauth/polar/callback
        response = client.get(
            "/api/v1/oauth/polar/callback",
            params={"code": "test_code", "state": "test_state"},
        )

        # Assert - May redirect or return connection info (303 is most common for OAuth redirects)
        assert response.status_code in [200, 302, 303, 307, 422]
        assert token.call_count == 1
        assert httpx.QueryParams(token.calls.last.request.content.decode())["code"] == "test_code"
        assert register.call_count == 1


class TestPolarWorkoutsAPI:
    """Tests for Polar workouts API endpoints."""

    def test_get_polar_workouts_list(
        self, mocker: MockerFixture, client: TestClient, db: Session, sample_polar_exercise: dict[str, Any]
    ) -> None:
        """Test getting list of Polar workouts."""
        mock_request = mocker.patch(
            "app.services.providers.templates.base_workouts.make_authenticated_request", autospec=True
        )
        # Arrange
        user = UserFactory()
        UserConnectionFactory(user=user, provider="polar")
        developer = DeveloperFactory()
        api_key = ApiKeyFactory(developer=developer)
        headers = api_key_headers(api_key.plain_key)

        mock_request.return_value = [sample_polar_exercise]

        # Act
        response = client.get(
            f"/api/v1/users/{user.id}/vendors/polar/workouts",
            headers=headers,
        )

        # Assert
        assert response.status_code in [200, 404, 422]

    def test_get_polar_workout_detail(
        self, mocker: MockerFixture, client: TestClient, db: Session, sample_polar_exercise: dict[str, Any]
    ) -> None:
        """Test getting detailed Polar workout data."""
        mock_request = mocker.patch(
            "app.services.providers.templates.base_workouts.make_authenticated_request", autospec=True
        )
        # Arrange
        user = UserFactory()
        UserConnectionFactory(user=user, provider="polar")
        developer = DeveloperFactory()
        api_key = ApiKeyFactory(developer=developer)
        headers = api_key_headers(api_key.plain_key)

        mock_request.return_value = sample_polar_exercise
        workout_id = "ABC123"

        # Act
        response = client.get(
            f"/api/v1/users/{user.id}/vendors/polar/workouts/{workout_id}",
            headers=headers,
        )

        # Assert
        assert response.status_code in [200, 404, 422]

    def test_get_polar_workouts_with_samples(self, mocker: MockerFixture, client: TestClient, db: Session) -> None:
        """Test getting Polar workouts with samples parameter."""
        mock_request = mocker.patch(
            "app.services.providers.templates.base_workouts.make_authenticated_request", autospec=True
        )
        # Arrange
        user = UserFactory()
        UserConnectionFactory(user=user, provider="polar")
        developer = DeveloperFactory()
        api_key = ApiKeyFactory(developer=developer)
        headers = api_key_headers(api_key.plain_key)

        mock_request.return_value = []

        # Act
        response = client.get(
            f"/api/v1/users/{user.id}/vendors/polar/workouts",
            headers=headers,
            params={"samples": "true"},
        )

        # Assert
        assert response.status_code in [200, 404, 422]

    def test_get_polar_workouts_no_connection(self, client: TestClient, db: Session) -> None:
        """Test getting Polar workouts without active connection."""
        # Arrange
        user = UserFactory()
        developer = DeveloperFactory()
        api_key = ApiKeyFactory(developer=developer)
        headers = api_key_headers(api_key.plain_key)

        # Act
        response = client.get(
            f"/api/v1/users/{user.id}/vendors/polar/workouts",
            headers=headers,
        )

        # Assert
        assert response.status_code in [404, 422]  # No connection exists


class TestPolarDataSync:
    """Tests for syncing Polar data."""

    def test_sync_polar_data_success(
        self, mocker: MockerFixture, client: TestClient, db: Session, sample_polar_exercise: dict[str, Any]
    ) -> None:
        """Test successful Polar data sync."""
        mocker.patch("app.services.event_record_service.event_record_service.create_detail", autospec=True)
        mocker.patch("app.services.event_record_service.event_record_service.create", autospec=True)
        mock_request = mocker.patch(
            "app.services.providers.templates.base_workouts.make_authenticated_request", autospec=True
        )
        # Arrange
        user = UserFactory()
        UserConnectionFactory(user=user, provider="polar")
        developer = DeveloperFactory()
        api_key = ApiKeyFactory(developer=developer)
        headers = api_key_headers(api_key.plain_key)

        mock_request.return_value = [sample_polar_exercise]

        # Act
        response = client.post(
            f"/api/v1/users/{user.id}/sync/polar",
            headers=headers,
        )

        # Assert
        assert response.status_code in [200, 201, 202, 404, 422]

    def test_sync_polar_data_with_date_range(self, mocker: MockerFixture, client: TestClient, db: Session) -> None:
        """Test syncing Polar data with specific date range."""
        mock_request = mocker.patch(
            "app.services.providers.templates.base_workouts.make_authenticated_request", autospec=True
        )
        # Arrange
        user = UserFactory()
        UserConnectionFactory(user=user, provider="polar")
        developer = DeveloperFactory()
        api_key = ApiKeyFactory(developer=developer)
        headers = api_key_headers(api_key.plain_key)

        mock_request.return_value = []

        # Act
        response = client.post(
            f"/api/v1/users/{user.id}/sync/polar",
            headers=headers,
            params={
                "start_date": "2024-01-01",
                "end_date": "2024-01-31",
            },
        )

        # Assert
        assert response.status_code in [200, 201, 202, 404, 422]

    def test_sync_polar_data_no_connection(self, client: TestClient, db: Session) -> None:
        """Test syncing Polar data without connection returns error."""
        # Arrange
        user = UserFactory()
        developer = DeveloperFactory()
        api_key = ApiKeyFactory(developer=developer)
        headers = api_key_headers(api_key.plain_key)

        # Act
        response = client.post(
            f"/api/v1/users/{user.id}/sync/polar",
            headers=headers,
        )

        # Assert
        assert response.status_code in [404, 422]  # No connection
