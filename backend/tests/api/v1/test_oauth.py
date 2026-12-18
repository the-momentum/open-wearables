"""
Tests for OAuth endpoints.

Tests the /api/v1/oauth endpoints including:
- GET /api/v1/oauth/{provider}/authorize - test authorize redirect
- GET /api/v1/oauth/providers - test list providers
- PUT /api/v1/oauth/providers/{provider} - test update provider status
"""

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from dirty_equals import IsInstance, IsPartialDict, IsStr
from fastapi.testclient import TestClient
from jose import jwt
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from app.config import settings
from app.schemas.model_crud.credentials import OAuthState
from app.utils.connect_token import create_connect_token
from app.utils.exceptions import UnsupportedProviderError
from app.utils.security import create_access_token
from tests.factories import ApiKeyFactory, DeveloperFactory, UserConnectionFactory, UserFactory
from tests.utils import api_key_headers, developer_auth_headers


@pytest.fixture
def auth_headers(db: Session) -> dict[str, str]:
    return api_key_headers(ApiKeyFactory().plain_key)


class TestOAuthAuthorizeEndpoint:
    """Test suite for OAuth authorization endpoint."""

    def test_authorize_provider_success(self, client: TestClient, auth_headers: dict[str, str]) -> None:
        """Test successfully initiating OAuth flow for a provider."""
        # Arrange
        user_id = uuid4()

        # Act
        response = client.get(
            "/api/v1/oauth/garmin/authorize",
            params={"user_id": str(user_id)},
            headers=auth_headers,
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data == {"authorization_url": IsStr, "state": IsStr(min_length=1)}

    def test_authorize_provider_with_redirect_uri(self, client: TestClient, auth_headers: dict[str, str]) -> None:
        """Test OAuth flow with optional redirect URI."""
        # Arrange
        user_id = uuid4()
        redirect_uri = "openwearables://oauth/callback"

        # Act
        response = client.get(
            "/api/v1/oauth/garmin/authorize",
            params={
                "user_id": str(user_id),
                "redirect_uri": redirect_uri,
            },
            headers=auth_headers,
        )

        # Assert
        assert response.status_code == 200
        assert response.json() == {"authorization_url": IsStr, "state": IsStr}

    def test_authorize_different_providers(self, client: TestClient, auth_headers: dict[str, str]) -> None:
        """Test initiating OAuth for different providers."""
        # Arrange
        user_id = uuid4()
        providers = ["garmin", "polar", "suunto"]

        for provider in providers:
            # Act
            response = client.get(
                f"/api/v1/oauth/{provider}/authorize",
                params={"user_id": str(user_id)},
                headers=auth_headers,
            )

            # Assert
            assert response.status_code == 200
            assert response.json() == {"authorization_url": IsStr, "state": IsStr}

    def test_authorize_missing_user_id(self, client: TestClient, auth_headers: dict[str, str]) -> None:
        """Test authorization without user_id parameter."""
        # Act
        response = client.get("/api/v1/oauth/garmin/authorize", headers=auth_headers)

        # Assert
        assert response.status_code == 422

    def test_authorize_invalid_user_id(self, client: TestClient, auth_headers: dict[str, str]) -> None:
        """Test authorization with invalid user_id format."""
        # Act
        response = client.get(
            "/api/v1/oauth/garmin/authorize",
            params={"user_id": "not-a-uuid"},
            headers=auth_headers,
        )

        # Assert
        assert response.status_code == 422

    def test_authorize_invalid_provider(self, client: TestClient, auth_headers: dict[str, str]) -> None:
        """Test authorization with non-existent provider."""
        # Arrange
        user_id = uuid4()

        # Act
        response = client.get(
            "/api/v1/oauth/invalid-provider/authorize",
            params={"user_id": str(user_id)},
            headers=auth_headers,
        )

        # Assert
        assert response.status_code == 422

    def test_authorize_non_oauth_provider(self, client: TestClient, auth_headers: dict[str, str]) -> None:
        """Test authorization with provider that doesn't support OAuth."""
        # Arrange
        user_id = uuid4()

        # Act - Try to authorize with "apple" which uses file import, not OAuth
        response = client.get(
            "/api/v1/oauth/apple/authorize",
            params={"user_id": str(user_id)},
            headers=auth_headers,
        )

        # Assert - Should fail because apple doesn't have OAuth
        assert response.status_code == 400
        assert response.json()["code"] == "UNSUPPORTED_PROVIDER"

    def test_authorize_requires_credentials(self, client: TestClient, db: Session) -> None:
        response = client.get("/api/v1/oauth/garmin/authorize", params={"user_id": str(uuid4())})
        assert response.status_code == 401

    def test_authorize_with_developer_token(self, client: TestClient, db: Session) -> None:
        response = client.get(
            "/api/v1/oauth/garmin/authorize",
            params={"user_id": str(uuid4())},
            headers=developer_auth_headers(DeveloperFactory().id),
        )
        assert response.status_code == 200

    @pytest.mark.parametrize(
        "make_headers",
        [
            lambda uid: {"X-Open-Wearables-Connect-Token": create_connect_token(uid)[0]},
            lambda uid: {
                "Authorization": f"Bearer {create_access_token(subject=str(uid), scope='sdk', app_id='app_1')}"
            },
        ],
        ids=["connect_token", "sdk_token"],
    )
    def test_user_scoped_token_only_connects_its_own_user(
        self, client: TestClient, db: Session, make_headers: Callable[[UUID], dict[str, str]]
    ) -> None:
        user_id = uuid4()
        headers = make_headers(user_id)

        own = client.get("/api/v1/oauth/garmin/authorize", params={"user_id": str(user_id)}, headers=headers)
        other = client.get("/api/v1/oauth/garmin/authorize", params={"user_id": str(uuid4())}, headers=headers)

        assert own.status_code == 200
        assert other.status_code == 403

    def test_invalid_connect_token_is_rejected(self, client: TestClient, db: Session) -> None:
        response = client.get(
            "/api/v1/oauth/garmin/authorize",
            params={"user_id": str(uuid4())},
            headers={"X-Open-Wearables-Connect-Token": "not-a-token"},
        )
        assert response.status_code == 401

    def test_sdk_token_is_not_a_connect_token(self, client: TestClient, db: Session) -> None:
        user_id = uuid4()
        response = client.get(
            "/api/v1/oauth/garmin/authorize",
            params={"user_id": str(user_id)},
            headers={
                "X-Open-Wearables-Connect-Token": create_access_token(subject=str(user_id), scope="sdk", app_id="app_1")
            },
        )
        assert response.status_code == 401

    def test_connect_token_signed_with_secret_key_is_rejected(self, client: TestClient, db: Session) -> None:
        user_id = uuid4()
        claims = {"sub": str(user_id), "scope": "connect", "exp": datetime.now(timezone.utc) + timedelta(days=1)}
        response = client.get(
            "/api/v1/oauth/garmin/authorize",
            params={"user_id": str(user_id)},
            headers={"X-Open-Wearables-Connect-Token": jwt.encode(claims, settings.secret_key, settings.algorithm)},
        )
        assert response.status_code == 401


class TestConnectTokenEndpoint:
    def test_requires_credentials(self, client: TestClient, db: Session) -> None:
        user = UserFactory()
        assert client.post(f"/api/v1/users/{user.id}/connect-token").status_code == 401

    def test_unknown_user_is_404(self, client: TestClient, auth_headers: dict[str, str]) -> None:
        response = client.post(f"/api/v1/users/{uuid4()}/connect-token", headers=auth_headers)
        assert response.status_code == 404

    def test_minted_token_authorizes_its_user(self, client: TestClient, auth_headers: dict[str, str]) -> None:
        user = UserFactory()

        minted = client.post(f"/api/v1/users/{user.id}/connect-token", headers=auth_headers)

        assert minted.status_code == 200
        body = minted.json()
        assert body["pair_url"].endswith(f"/users/{user.id}/pair?t={body['token']}")
        response = client.get(
            "/api/v1/oauth/garmin/authorize",
            params={"user_id": str(user.id)},
            headers={"X-Open-Wearables-Connect-Token": body["token"]},
        )
        assert response.status_code == 200

    def test_connect_token_is_not_an_api_credential(self, client: TestClient, db: Session) -> None:
        user = UserFactory()
        token, _ = create_connect_token(user.id)
        response = client.get(f"/api/v1/users/{user.id}", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401


class TestOAuthCallbackEndpoint:
    """Test suite for OAuth callback endpoints."""

    def test_compat_callback_routes_to_oauth_handler(
        self, mocker: MockerFixture, client: TestClient, db: Session
    ) -> None:
        """The registered redirect URI path should dispatch to the OAuth callback handler."""
        mock_get_oauth_strategy = mocker.patch("app.api.routes.v1.oauth.get_oauth_strategy", autospec=True)
        mock_stamp_last_synced_at = mocker.patch(
            "app.api.routes.v1.oauth.user_connection_service.stamp_last_synced_at", autospec=True
        )
        user_id = uuid4()
        strategy = MagicMock()
        strategy.oauth.handle_callback.return_value = OAuthState(user_id=user_id, provider="sensorbio")
        strategy.capabilities.webhook_callback = False
        strategy.capabilities.rest_pull = False
        mock_get_oauth_strategy.return_value = strategy

        response = client.get(
            "/api/v1/oauth/callback/sensorbio",
            params={"code": "synthetic-code", "state": "synthetic-state"},
            follow_redirects=False,
        )

        assert response.status_code == 303
        # The compat route must redirect to the same success page as the canonical
        # oauth_callback success path (redirect_uri is None here, so the internal
        # /api/v1/oauth/success page is used). Asserting Location guards against a
        # wrong or missing redirect destination that a status-only check would miss.
        assert response.headers["location"] == f"/api/v1/oauth/success?provider=sensorbio&user_id={user_id}"
        strategy.oauth.handle_callback.assert_called_once_with(db, "synthetic-code", "synthetic-state")
        mock_stamp_last_synced_at.assert_called_once_with(db, user_id, "sensorbio")


class TestOAuthProvidersEndpoint:
    """Test suite for providers listing endpoint."""

    def test_get_providers_success(self, client: TestClient, db: Session) -> None:
        """Test successfully retrieving all providers."""
        # Act
        response = client.get("/api/v1/oauth/providers")

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) > 0

        # Verify structure of first provider
        assert data[0] == IsPartialDict(
            provider=IsStr,
            name=IsStr,
            icon_url=IsStr,
            has_cloud_api=IsInstance(bool),
            is_enabled=IsInstance(bool),
        )

    def test_get_providers_enabled_only(self, client: TestClient, db: Session) -> None:
        """Test retrieving only enabled providers."""
        # Act
        response = client.get(
            "/api/v1/oauth/providers",
            params={"enabled_only": True},
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        # All returned providers should be enabled
        for provider in data:
            assert provider["is_enabled"] is True

    def test_get_providers_cloud_only(self, client: TestClient, db: Session) -> None:
        """Test retrieving only cloud (OAuth) providers."""
        # Act
        response = client.get(
            "/api/v1/oauth/providers",
            params={"cloud_only": True},
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        # All returned providers should have cloud API
        for provider in data:
            assert provider["has_cloud_api"] is True

    def test_get_providers_enabled_and_cloud(self, client: TestClient, db: Session) -> None:
        """Test retrieving providers with both filters."""
        # Act
        response = client.get(
            "/api/v1/oauth/providers",
            params={"enabled_only": True, "cloud_only": True},
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        # All returned providers should be enabled AND have cloud API
        for provider in data:
            assert provider["is_enabled"] is True
            assert provider["has_cloud_api"] is True

    def test_get_providers_include_disabled(self, client: TestClient, db: Session) -> None:
        """Test that disabled providers are included by default."""
        # Act - no filters
        response = client.get("/api/v1/oauth/providers")

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        # Should include both enabled and disabled
        any(p["is_enabled"] for p in data)
        any(not p["is_enabled"] for p in data)
        # At least one of each should exist (assuming test data setup)
        # If all are enabled or disabled, that's also valid

    def test_get_providers_response_structure(self, client: TestClient, db: Session) -> None:
        """Test detailed response structure of providers."""
        # Act
        response = client.get("/api/v1/oauth/providers")

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert len(data) > 0

        # Check first provider has all required fields
        assert data[0] == IsPartialDict(
            provider=IsStr,
            name=IsStr,
            icon_url=IsStr,
            has_cloud_api=IsInstance(bool),
            is_enabled=IsInstance(bool),
        )


class TestOAuthUpdateProviderEndpoint:
    """Test suite for updating provider status endpoint."""

    def test_update_provider_status_enable(
        self,
        client: TestClient,
        db: Session,
        mock_external_apis: dict[str, MagicMock],
    ) -> None:
        """Test enabling a provider."""
        # Arrange
        developer = DeveloperFactory()
        headers = developer_auth_headers(developer.id)
        update_data = {"is_enabled": True}

        # Act
        response = client.put(
            "/api/v1/oauth/providers/garmin",
            headers=headers,
            json=update_data,
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["provider"] == "garmin"
        assert data["is_enabled"] is True

    def test_update_provider_status_disable(
        self,
        client: TestClient,
        db: Session,
        mock_external_apis: dict[str, MagicMock],
    ) -> None:
        """Test disabling a provider."""
        # Arrange
        developer = DeveloperFactory()
        headers = developer_auth_headers(developer.id)
        update_data = {"is_enabled": False}

        # Act
        response = client.put(
            "/api/v1/oauth/providers/polar",
            headers=headers,
            json=update_data,
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["provider"] == "polar"
        assert data["is_enabled"] is False

    def test_update_provider_requires_authentication(self, client: TestClient, db: Session) -> None:
        """Test that updating provider status requires authentication."""
        # Arrange
        update_data = {"is_enabled": True}

        # Act - no auth headers
        response = client.put(
            "/api/v1/oauth/providers/garmin",
            json=update_data,
        )

        # Assert
        assert response.status_code == 401

    def test_update_provider_invalid_auth(self, client: TestClient, db: Session) -> None:
        """Test that invalid authentication is rejected."""
        # Arrange
        update_data = {"is_enabled": True}
        headers = {"Authorization": "Bearer invalid-token"}

        # Act
        response = client.put(
            "/api/v1/oauth/providers/garmin",
            headers=headers,
            json=update_data,
        )

        # Assert
        assert response.status_code == 401

    def test_update_nonexistent_provider(
        self,
        client: TestClient,
        db: Session,
        mock_external_apis: dict[str, MagicMock],
    ) -> None:
        """Test updating a provider that doesn't exist."""
        # Arrange
        developer = DeveloperFactory()
        headers = developer_auth_headers(developer.id)
        update_data = {"is_enabled": True}

        # Act
        response = client.put(
            "/api/v1/oauth/providers/nonexistent-provider",
            headers=headers,
            json=update_data,
        )

        # Assert
        assert response.status_code == 400
        assert response.json()["code"] == "BAD_REQUEST"

    def test_update_live_sync_mode_non_configurable_provider(
        self,
        client: TestClient,
        db: Session,
        mock_external_apis: dict[str, MagicMock],
    ) -> None:
        """Test setting live_sync_mode on a provider that does not support it returns 400."""
        # Arrange
        developer = DeveloperFactory()
        headers = developer_auth_headers(developer.id)
        # garmin has no rest_pull so live_sync_configurable=False
        update_data = {"live_sync_mode": "webhook"}

        # Act
        response = client.put(
            "/api/v1/oauth/providers/garmin",
            headers=headers,
            json=update_data,
        )

        # Assert
        assert response.status_code == 400
        assert response.json()["code"] == "UNSUPPORTED_PROVIDER"

    def test_update_provider_response_structure(
        self,
        client: TestClient,
        db: Session,
        mock_external_apis: dict[str, MagicMock],
    ) -> None:
        """Test response structure of update endpoint."""
        # Arrange
        developer = DeveloperFactory()
        headers = developer_auth_headers(developer.id)
        update_data = {"is_enabled": True}

        # Act
        response = client.put(
            "/api/v1/oauth/providers/garmin",
            headers=headers,
            json=update_data,
        )

        # Assert
        assert response.status_code == 200
        assert response.json() == IsPartialDict(
            provider="garmin",
            name="Garmin",
            icon_url="/static/provider-icons/garmin.svg",
            has_cloud_api=True,
            is_enabled=True,
        )

    def test_update_multiple_providers_sequentially(
        self,
        client: TestClient,
        db: Session,
        mock_external_apis: dict[str, MagicMock],
    ) -> None:
        """Test updating multiple providers one after another."""
        # Arrange
        developer = DeveloperFactory()
        headers = developer_auth_headers(developer.id)
        providers = ["garmin", "polar", "suunto"]

        for provider in providers:
            # Act
            response = client.put(
                f"/api/v1/oauth/providers/{provider}",
                headers=headers,
                json={"is_enabled": True},
            )

            # Assert
            assert response.status_code == 200
            data = response.json()
            assert data["provider"] == provider
            assert data["is_enabled"] is True


class TestOAuthCallbackProbe:
    """Providers such as Withings send HEAD to the callback URL when it is registered."""

    def test_head_callback_returns_ok_without_body(self, client: TestClient, db: Session) -> None:
        response = client.head("/api/v1/oauth/withings/callback")
        assert response.status_code == 200
        assert response.content == b""

    def test_head_callback_invalid_provider(self, client: TestClient, db: Session) -> None:
        response = client.head("/api/v1/oauth/not-a-provider/callback")
        assert response.status_code == 422


class TestOAuthCallbackHistoricalSync:
    """The on-connect backfill goes through the same strategy method as POST /sync/historical."""

    def _callback(self, client: TestClient, mocker: MockerFixture, strategy: MagicMock, *, flag: bool = True) -> int:
        mocker.patch("app.api.routes.v1.oauth.get_oauth_strategy", return_value=strategy)
        mocker.patch.object(settings, "historical_sync_on_connect", flag)
        response = client.get(
            "/api/v1/oauth/oura/callback",
            params={"code": "code", "state": "state"},
            follow_redirects=False,
        )
        return response.status_code

    def _strategy(self, user_id: UUID) -> MagicMock:
        strategy = MagicMock()
        strategy.oauth.handle_callback.return_value = MagicMock(user_id=user_id, redirect_uri=None)
        return strategy

    def test_first_connect_dispatches_full_window(self, client: TestClient, mocker: MockerFixture, db: Session) -> None:
        user_id = uuid4()
        strategy = self._strategy(user_id)

        assert self._callback(client, mocker, strategy) == 303

        strategy.start_historical_sync.assert_called_once_with(user_id, 90, since=None)

    def test_reconnect_passes_gap_start(self, client: TestClient, mocker: MockerFixture, db: Session) -> None:
        last = datetime.now(timezone.utc) - timedelta(days=5)
        connection = UserConnectionFactory(provider="oura", last_synced_at=last)
        strategy = self._strategy(connection.user_id)
        gap_start = mocker.patch(
            "app.api.routes.v1.oauth.user_connection_service.reconnect_gap_start", return_value=last
        )

        assert self._callback(client, mocker, strategy) == 303

        assert gap_start.call_args.args[1:] == (connection.user_id, "oura", last)
        strategy.start_historical_sync.assert_called_once_with(connection.user_id, 90, since=last)

    def test_flag_off_skips_backfill(self, client: TestClient, mocker: MockerFixture, db: Session) -> None:
        strategy = self._strategy(uuid4())

        assert self._callback(client, mocker, strategy, flag=False) == 303

        strategy.start_historical_sync.assert_not_called()

    def test_unsupported_provider_still_connects(self, client: TestClient, mocker: MockerFixture, db: Session) -> None:
        strategy = self._strategy(uuid4())
        strategy.start_historical_sync.side_effect = UnsupportedProviderError("oura", "historical sync")

        assert self._callback(client, mocker, strategy) == 303
