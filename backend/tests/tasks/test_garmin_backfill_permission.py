"""Tests for Garmin backfill permission checking.

Verifies that start_full_backfill skips when the user has not granted
HISTORICAL_DATA_EXPORT in their Garmin connection scope.
"""

from collections.abc import Generator
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
import redis
import respx
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from app.integrations.celery.tasks.garmin.backfill_task import start_full_backfill
from app.models import User, UserConnection
from app.repositories.user_connection_repository import UserConnectionRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import ConnectionStatus
from app.schemas.model_crud.credentials import OAuthState, OAuthTokenResponse
from app.services.providers.garmin.oauth import GarminOAuth
from tests.factories import UserConnectionFactory, UserFactory

MODULE = "app.integrations.celery.tasks.garmin.backfill_task"
TRIGGER_MODULE = "app.integrations.celery.tasks.garmin.backfill_trigger"


def _make_connection(scope: str | None) -> UserConnection:
    return UserConnection(scope=scope)


@pytest.fixture
def _patch_redis() -> Generator[MagicMock, None, None]:
    with patch(f"{MODULE}.get_redis_client", autospec=True) as mock_get:
        mock = mock_get.return_value = MagicMock(spec=redis.Redis)
        mock.get.return_value = None
        yield mock


@pytest.fixture
def _patch_session() -> Generator[MagicMock, None, None]:
    mock_db = MagicMock(spec=Session)
    with patch(f"{MODULE}.SessionLocal", autospec=True) as mock:
        mock.return_value.__enter__ = MagicMock(return_value=mock_db)
        mock.return_value.__exit__ = MagicMock(return_value=None)
        yield mock


class TestBackfillPermissionCheck:
    """Ensure start_full_backfill respects HISTORICAL_DATA_EXPORT scope."""

    @pytest.mark.usefixtures("_patch_redis", "_patch_session")
    def test_skips_without_historical_data_export(self, mocker: MockerFixture) -> None:
        mock_repo_cls = mocker.patch(f"{MODULE}.UserConnectionRepository", autospec=True)
        mock_repo_cls.return_value.get_by_user_and_provider.return_value = _make_connection(
            "ACTIVITY_EXPORT HEALTH_EXPORT"
        )

        result = start_full_backfill(str(uuid4()))

        assert result["status"] == "skipped"
        assert "HISTORICAL_DATA_EXPORT" in result["reason"]

    @pytest.mark.usefixtures("_patch_redis", "_patch_session")
    def test_proceeds_when_scope_is_none(self, mocker: MockerFixture) -> None:
        """scope=None means permissions fetch failed during OAuth — treat as unknown and proceed."""
        mock_repo_cls = mocker.patch(f"{MODULE}.UserConnectionRepository", autospec=True)
        mock_repo_cls.return_value.get_by_user_and_provider.return_value = _make_connection(None)

        with (
            patch(f"{MODULE}.acquire_backfill_lock", autospec=True, return_value=True),
            patch(f"{MODULE}.set_trace_id", autospec=True, return_value="trace-123"),
            patch(f"{MODULE}.get_current_window", autospec=True, return_value=0),
            patch(f"{MODULE}.init_window_state", autospec=True),
            patch(f"{MODULE}.reset_type_status", autospec=True),
            patch(f"{MODULE}.trigger_backfill_for_type", autospec=True),
        ):
            result = start_full_backfill(str(uuid4()))

        assert result["status"] == "started"

    @pytest.mark.usefixtures("_patch_redis", "_patch_session")
    def test_proceeds_with_historical_data_export(self, mocker: MockerFixture) -> None:
        mock_repo_cls = mocker.patch(f"{MODULE}.UserConnectionRepository", autospec=True)
        mock_repo_cls.return_value.get_by_user_and_provider.return_value = _make_connection(
            "ACTIVITY_EXPORT HISTORICAL_DATA_EXPORT"
        )

        with (
            patch(f"{MODULE}.acquire_backfill_lock", autospec=True, return_value=True),
            patch(f"{MODULE}.set_trace_id", autospec=True, return_value="trace-123"),
            patch(f"{MODULE}.get_current_window", autospec=True, return_value=0),
            patch(f"{MODULE}.init_window_state", autospec=True),
            patch(f"{MODULE}.reset_type_status", autospec=True),
            patch(f"{MODULE}.trigger_backfill_for_type", autospec=True),
        ):
            result = start_full_backfill(str(uuid4()))

        assert result["status"] == "started"

    @pytest.mark.usefixtures("_patch_redis", "_patch_session")
    def test_proceeds_when_scope_contains_stale_oauth_scopes(self, mocker: MockerFixture) -> None:
        """Stale OAuth token scopes stored before this fix are not Garmin permissions — treat as unknown."""
        mock_repo_cls = mocker.patch(f"{MODULE}.UserConnectionRepository", autospec=True)
        mock_repo_cls.return_value.get_by_user_and_provider.return_value = _make_connection("PARTNER_READ CONNECT_READ")

        with (
            patch(f"{MODULE}.acquire_backfill_lock", autospec=True, return_value=True),
            patch(f"{MODULE}.set_trace_id", autospec=True, return_value="trace-123"),
            patch(f"{MODULE}.get_current_window", autospec=True, return_value=0),
            patch(f"{MODULE}.init_window_state", autospec=True),
            patch(f"{MODULE}.reset_type_status", autospec=True),
            patch(f"{MODULE}.trigger_backfill_for_type", autospec=True),
        ):
            result = start_full_backfill(str(uuid4()))

        assert result["status"] == "started"

    @pytest.mark.usefixtures("_patch_redis")
    def test_proceeds_after_oauth_save_when_permissions_fetch_fails(
        self, respx_mock: respx.MockRouter, db: Session
    ) -> None:
        """A Garmin connection saved after a failed /user/permissions call keeps scope=None and starts backfill."""
        user = UserFactory()
        respx_mock.get("https://apis.garmin.com/partner-gateway/rest/user/id").respond(
            200, json={"userId": "garmin_user_403"}
        )
        respx_mock.get("https://apis.garmin.com/partner-gateway/rest/user/permissions").respond(403)

        garmin_oauth = GarminOAuth(
            user_repo=UserRepository(User),
            connection_repo=UserConnectionRepository(),
            provider_name="garmin",
            api_base_url="https://apis.garmin.com",
        )
        token_response = OAuthTokenResponse(
            access_token="test_access_token",
            token_type="Bearer",
            expires_in=3600,
            refresh_token="test_refresh_token",
            scope="PARTNER_WRITE PARTNER_READ CONNECT_READ CONNECT_WRITE",
        )
        oauth_state = OAuthState(user_id=user.id, provider="garmin")

        user_info = garmin_oauth._get_provider_user_info(token_response, str(user.id))
        garmin_oauth._save_connection(db, user.id, token_response, user_info, oauth_state)

        session_cm = MagicMock()
        session_cm.__enter__.return_value = db
        session_cm.__exit__.return_value = None

        with (
            patch(f"{MODULE}.SessionLocal", autospec=True, return_value=session_cm),
            patch(f"{MODULE}.acquire_backfill_lock", autospec=True, return_value=True),
            patch(f"{MODULE}.set_trace_id", autospec=True, return_value="trace-123"),
            patch(f"{MODULE}.try_become_primary", autospec=True, return_value=(True, "shared-token", None)),
            patch(f"{MODULE}.store_primary_token", autospec=True),
            patch(f"{MODULE}.get_current_window", autospec=True, return_value=0),
            patch(f"{MODULE}.init_window_state", autospec=True),
            patch(f"{MODULE}.reset_type_status", autospec=True),
            patch(f"{MODULE}.trigger_backfill_for_type", autospec=True),
        ):
            result = start_full_backfill(str(user.id))

        assert result["status"] == "started"

    @pytest.mark.usefixtures("_patch_redis")
    def test_proceeds_after_oauth_reconnect_clears_stale_scope_when_permissions_fetch_fails(
        self, respx_mock: respx.MockRouter, db: Session
    ) -> None:
        """Reconnecting a Garmin connection with stale OAuth scopes clears scope and allows backfill."""
        user = UserFactory()
        UserConnectionFactory(
            user=user,
            provider="garmin",
            provider_user_id="garmin_user_stale_reconnect",
            status=ConnectionStatus.REVOKED,
            scope="PARTNER_WRITE PARTNER_READ CONNECT_READ CONNECT_WRITE",
        )
        respx_mock.get("https://apis.garmin.com/partner-gateway/rest/user/id").respond(
            200, json={"userId": "garmin_user_stale_reconnect"}
        )
        respx_mock.get("https://apis.garmin.com/partner-gateway/rest/user/permissions").respond(403)

        connection_repo = UserConnectionRepository()
        garmin_oauth = GarminOAuth(
            user_repo=UserRepository(User),
            connection_repo=connection_repo,
            provider_name="garmin",
            api_base_url="https://apis.garmin.com",
        )
        token_response = OAuthTokenResponse(
            access_token="new_access_token",
            token_type="Bearer",
            expires_in=3600,
            refresh_token="new_refresh_token",
            scope="PARTNER_WRITE PARTNER_READ CONNECT_READ CONNECT_WRITE",
        )
        oauth_state = OAuthState(user_id=user.id, provider="garmin")

        user_info = garmin_oauth._get_provider_user_info(token_response, str(user.id))
        garmin_oauth._save_connection(db, user.id, token_response, user_info, oauth_state)

        connection = connection_repo.get_by_user_and_provider(db, user.id, "garmin")
        assert connection is not None
        assert connection.scope is None

        session_cm = MagicMock()
        session_cm.__enter__.return_value = db
        session_cm.__exit__.return_value = None

        with (
            patch(f"{MODULE}.SessionLocal", autospec=True, return_value=session_cm),
            patch(f"{MODULE}.acquire_backfill_lock", autospec=True, return_value=True),
            patch(f"{MODULE}.set_trace_id", autospec=True, return_value="trace-123"),
            patch(f"{MODULE}.try_become_primary", autospec=True, return_value=(True, "shared-token", None)),
            patch(f"{MODULE}.store_primary_token", autospec=True),
            patch(f"{MODULE}.get_current_window", autospec=True, return_value=0),
            patch(f"{MODULE}.init_window_state", autospec=True),
            patch(f"{MODULE}.reset_type_status", autospec=True),
            patch(f"{MODULE}.trigger_backfill_for_type", autospec=True),
        ):
            result = start_full_backfill(str(user.id))

        assert result["status"] == "started"

    @pytest.mark.usefixtures("_patch_redis")
    def test_skips_after_oauth_reconnect_preserves_garmin_permissions_without_historical(
        self, respx_mock: respx.MockRouter, db: Session
    ) -> None:
        """Reconnecting preserves genuine Garmin permissions when fetch fails and keeps backfill gated."""
        user = UserFactory()
        UserConnectionFactory(
            user=user,
            provider="garmin",
            provider_user_id="garmin_user_valid_reconnect",
            status=ConnectionStatus.ACTIVE,
            scope="ACTIVITY_EXPORT HEALTH_EXPORT",
        )
        respx_mock.get("https://apis.garmin.com/partner-gateway/rest/user/id").respond(
            200, json={"userId": "garmin_user_valid_reconnect"}
        )
        respx_mock.get("https://apis.garmin.com/partner-gateway/rest/user/permissions").respond(500)

        connection_repo = UserConnectionRepository()
        garmin_oauth = GarminOAuth(
            user_repo=UserRepository(User),
            connection_repo=connection_repo,
            provider_name="garmin",
            api_base_url="https://apis.garmin.com",
        )
        token_response = OAuthTokenResponse(
            access_token="new_access_token",
            token_type="Bearer",
            expires_in=3600,
            refresh_token="new_refresh_token",
            scope="PARTNER_WRITE PARTNER_READ CONNECT_READ CONNECT_WRITE",
        )
        oauth_state = OAuthState(user_id=user.id, provider="garmin")

        user_info = garmin_oauth._get_provider_user_info(token_response, str(user.id))
        garmin_oauth._save_connection(db, user.id, token_response, user_info, oauth_state)

        connection = connection_repo.get_by_user_and_provider(db, user.id, "garmin")
        assert connection is not None
        assert connection.scope == "ACTIVITY_EXPORT HEALTH_EXPORT"

        session_cm = MagicMock()
        session_cm.__enter__.return_value = db
        session_cm.__exit__.return_value = None

        with patch(f"{MODULE}.SessionLocal", autospec=True, return_value=session_cm):
            result = start_full_backfill(str(user.id))

        assert result["status"] == "skipped"
        assert "HISTORICAL_DATA_EXPORT" in result["reason"]
