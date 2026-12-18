"""
Tests for UserConnectionService.

Tests cover:
- Getting active connection count in date range
- Creating user connections
- Updating user connections
- Managing connection status
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import create_autospec, patch
from uuid import UUID, uuid4

from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from app.repositories.data_type_coverage_repository import data_type_coverage_repository
from app.schemas.auth import ConnectionStatus
from app.schemas.data_type_coverage import CoverageSpan
from app.schemas.model_crud.user_management import UserConnectionCreate, UserConnectionUpdate
from app.schemas.sync_status import DataTypeKind
from app.services.providers.templates.base_oauth import BaseOAuthTemplate
from app.services.user_connection_service import user_connection_service
from tests.factories import UserConnectionFactory, UserFactory


class TestUserConnectionServiceGetActiveCountInRange:
    """Test counting active connections in date range."""

    def test_get_active_count_in_range_with_active_connections(self, db: Session) -> None:
        """Should count active connections created within date range."""
        # Arrange
        user = UserFactory()
        now = datetime.now(timezone.utc)
        week_ago = now - timedelta(days=7)
        two_weeks_ago = now - timedelta(days=14)

        # Create connections at different times with different statuses
        UserConnectionFactory(
            user=user,
            provider="garmin",
            status=ConnectionStatus.ACTIVE,
            created_at=two_weeks_ago,
        )  # Before range
        UserConnectionFactory(
            user=user,
            provider="polar",
            status=ConnectionStatus.ACTIVE,
            created_at=week_ago + timedelta(days=1),
        )  # In range
        UserConnectionFactory(
            user=user,
            provider="suunto",
            status=ConnectionStatus.ACTIVE,
            created_at=now - timedelta(days=1),
        )  # In range
        UserConnectionFactory(
            user=user,
            provider="strava",
            status=ConnectionStatus.REVOKED,
            created_at=now - timedelta(hours=1),
        )  # In range but not active

        # Act
        count = user_connection_service.get_active_count_in_range(db, week_ago, now)

        # Assert
        # Should count only the 2 active connections within the range
        assert count == 2

    def test_get_active_count_in_range_excludes_inactive_status(self, db: Session) -> None:
        """Should exclude connections with inactive status."""
        # Arrange
        user = UserFactory()
        now = datetime.now(timezone.utc)
        week_ago = now - timedelta(days=7)

        # Create connections with different statuses
        UserConnectionFactory(
            user=user,
            provider="garmin",
            status=ConnectionStatus.ACTIVE,
            created_at=now - timedelta(days=1),
        )
        UserConnectionFactory(
            user=user,
            provider="polar",
            status=ConnectionStatus.EXPIRED,
            created_at=now - timedelta(days=2),
        )
        UserConnectionFactory(
            user=user,
            provider="suunto",
            status=ConnectionStatus.REVOKED,
            created_at=now - timedelta(days=3),
        )

        # Act
        count = user_connection_service.get_active_count_in_range(db, week_ago, now)

        # Assert
        # Only ACTIVE status should be counted
        assert count == 1

    def test_get_active_count_in_range_empty_result(self, db: Session) -> None:
        """Should return 0 when no active connections in range."""
        # Arrange
        now = datetime.now(timezone.utc)
        future = now + timedelta(days=7)
        far_future = future + timedelta(days=7)

        UserConnectionFactory()  # Created now, outside future range

        # Act
        count = user_connection_service.get_active_count_in_range(db, future, far_future)

        # Assert
        assert count == 0

    def test_get_active_count_in_range_boundary_inclusive(self, db: Session) -> None:
        """Should include connections at start boundary but exclude end boundary (half-open interval)."""
        # Arrange
        user = UserFactory()
        start = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 2, 1, 0, 0, 0, tzinfo=timezone.utc)  # End is exclusive

        # Create connections at boundaries
        UserConnectionFactory(
            user=user,
            provider="garmin",
            status=ConnectionStatus.ACTIVE,
            created_at=start,
        )  # At start (included)
        UserConnectionFactory(
            user=user,
            provider="polar",
            status=ConnectionStatus.ACTIVE,
            created_at=datetime(2024, 1, 31, 23, 59, 59, tzinfo=timezone.utc),
        )  # Just before end (included)
        UserConnectionFactory(
            user=user,
            provider="suunto",
            status=ConnectionStatus.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
        )  # Middle

        # Act
        count = user_connection_service.get_active_count_in_range(db, start, end)

        # Assert
        assert count == 3


class TestUserConnectionServiceCreate:
    """Test creating user connections."""

    def test_create_user_connection_basic(self, db: Session) -> None:
        """Should create user connection with all required fields."""
        # Arrange
        user = UserFactory()
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(days=30)

        connection_data = UserConnectionCreate(
            user_id=user.id,
            provider="garmin",
            provider_user_id="garmin_user_123",
            provider_username="athlete_123",
            access_token="access_token_abc",
            refresh_token="refresh_token_xyz",
            token_expires_at=expires_at,
            scope="read_all",
            status=ConnectionStatus.ACTIVE,
        )

        # Act
        connection = user_connection_service.create(db, connection_data)

        # Assert
        assert connection.id is not None
        assert connection.user_id == user.id
        assert connection.provider == "garmin"
        assert connection.provider_user_id == "garmin_user_123"
        assert connection.status == ConnectionStatus.ACTIVE
        assert connection.created_at is not None
        assert connection.updated_at is not None

    def test_create_user_connection_generates_id_and_timestamps(self, db: Session) -> None:
        """Should auto-generate ID and timestamps."""
        # Arrange
        user = UserFactory()
        connection_data = UserConnectionCreate(
            user_id=user.id,
            provider="polar",
            provider_user_id="polar_123",
            access_token="token",
            token_expires_at=datetime(2025, 12, 31, tzinfo=timezone.utc),
            status=ConnectionStatus.ACTIVE,
        )

        # Act
        connection = user_connection_service.create(db, connection_data)

        # Assert
        assert connection.id is not None
        assert connection.created_at is not None
        assert connection.updated_at is not None
        # Verify timestamps are recent
        assert (datetime.now(timezone.utc) - connection.created_at).total_seconds() < 60

    def test_create_user_connection_persists_to_database(self, db: Session) -> None:
        """Should persist connection to database."""
        # Arrange
        user = UserFactory()
        connection_data = UserConnectionCreate(
            user_id=user.id,
            provider="suunto",
            provider_user_id="suunto_123",
            access_token="token",
            token_expires_at=datetime(2025, 12, 31, tzinfo=timezone.utc),
            status=ConnectionStatus.ACTIVE,
        )

        # Act
        connection = user_connection_service.create(db, connection_data)

        # Assert - verify in database
        db_connection = user_connection_service.get(db, connection.id)
        assert db_connection is not None
        assert db_connection.provider == "suunto"


class TestUserConnectionServiceUpdate:
    """Test updating user connections."""

    def test_update_user_connection_status(self, db: Session) -> None:
        """Should update connection status."""
        # Arrange
        connection = UserConnectionFactory(status=ConnectionStatus.ACTIVE)
        update_data = UserConnectionUpdate(status=ConnectionStatus.REVOKED)

        # Act
        updated = user_connection_service.update(db, connection.id, update_data)

        # Assert
        assert updated is not None
        assert updated.status == ConnectionStatus.REVOKED
        assert updated.updated_at >= connection.updated_at

    def test_update_user_connection_tokens(self, db: Session) -> None:
        """Should update access and refresh tokens."""
        # Arrange
        connection = UserConnectionFactory()
        now = datetime.now(timezone.utc)
        new_expires = now + timedelta(days=60)

        update_data = UserConnectionUpdate(
            access_token="new_access_token",
            refresh_token="new_refresh_token",
            token_expires_at=new_expires,
        )

        # Act
        updated = user_connection_service.update(db, connection.id, update_data)

        # Assert
        assert updated is not None
        assert updated.access_token == "new_access_token"
        assert updated.refresh_token == "new_refresh_token"
        assert updated.token_expires_at == new_expires

    def test_update_user_connection_last_synced_at(self, db: Session) -> None:
        """Should update last_synced_at timestamp."""
        # Arrange
        connection = UserConnectionFactory(last_synced_at=None)
        now = datetime.now(timezone.utc)

        update_data = UserConnectionUpdate(last_synced_at=now)

        # Act
        updated = user_connection_service.update(db, connection.id, update_data)

        # Assert
        assert updated is not None
        assert updated.last_synced_at is not None
        assert (now - updated.last_synced_at).total_seconds() < 1

    def test_update_user_connection_sets_updated_at(self, db: Session) -> None:
        """Should automatically update updated_at timestamp."""
        # Arrange
        connection = UserConnectionFactory()
        original_updated_at = connection.updated_at

        update_data = UserConnectionUpdate(provider_username="new_username")

        # Act
        updated = user_connection_service.update(db, connection.id, update_data)

        # Assert
        assert updated is not None
        assert updated.updated_at > original_updated_at

    def test_update_nonexistent_connection_returns_none(self, db: Session) -> None:
        """Should return None when updating non-existent connection."""
        # Arrange
        fake_id = uuid4()
        update_data = UserConnectionUpdate(status=ConnectionStatus.REVOKED)

        # Act
        result = user_connection_service.update(db, fake_id, update_data, raise_404=False)

        # Assert
        assert result is None

    def test_update_user_connection_partial_update(self, db: Session) -> None:
        """Should update only specified fields."""
        # Arrange
        connection = UserConnectionFactory(
            provider_username="original_username",
            access_token="original_token",
            status=ConnectionStatus.ACTIVE,
        )

        update_data = UserConnectionUpdate(provider_username="updated_username")

        # Act
        updated = user_connection_service.update(db, connection.id, update_data)

        # Assert
        assert updated is not None
        assert updated.provider_username == "updated_username"
        assert updated.access_token == "original_token"  # Unchanged
        assert updated.status == ConnectionStatus.ACTIVE  # Unchanged


class TestUserConnectionServiceGet:
    """Test getting user connections."""

    def test_get_existing_connection(self, db: Session) -> None:
        """Should retrieve existing connection by ID."""
        # Arrange
        connection = UserConnectionFactory(provider="garmin")

        # Act
        retrieved = user_connection_service.get(db, connection.id)

        # Assert
        assert retrieved is not None
        assert retrieved.id == connection.id
        assert retrieved.provider == "garmin"

    def test_get_nonexistent_connection_returns_none(self, db: Session) -> None:
        """Should return None for non-existent connection."""
        # Arrange
        fake_id = uuid4()

        # Act
        result = user_connection_service.get(db, fake_id)

        # Assert
        assert result is None


class TestUserConnectionServiceDelete:
    """Test deleting user connections."""

    def test_delete_existing_connection(self, db: Session) -> None:
        """Should delete existing connection."""
        # Arrange
        connection = UserConnectionFactory()
        connection_id = connection.id

        # Act
        user_connection_service.delete(db, connection_id)

        # Assert
        result = user_connection_service.get(db, connection_id)
        assert result is None

    def test_delete_nonexistent_connection(self, db: Session) -> None:
        """Should handle deleting non-existent connection gracefully."""
        # Arrange
        fake_id = uuid4()

        # Act & Assert - should not raise error
        user_connection_service.delete(db, fake_id, raise_404=False)


class TestUserConnectionServiceConnectionStatus:
    """Test connection status management."""

    def test_create_connection_with_different_statuses(self, db: Session) -> None:
        """Should create connections with different status values."""
        # Arrange
        user = UserFactory()

        # Act & Assert
        providers = ["garmin", "polar", "suunto"]
        for status, provider in zip(
            [ConnectionStatus.ACTIVE, ConnectionStatus.REVOKED, ConnectionStatus.EXPIRED],
            providers,
        ):
            connection = UserConnectionFactory(user=user, provider=provider, status=status)
            assert connection.status == status

    def test_update_connection_status_transitions(self, db: Session) -> None:
        """Should handle status transitions."""
        # Arrange
        connection = UserConnectionFactory(status=ConnectionStatus.ACTIVE)

        # Act - transition from CONNECTED to REVOKED
        updated = user_connection_service.update(
            db,
            connection.id,
            UserConnectionUpdate(status=ConnectionStatus.REVOKED),
        )

        # Assert
        assert updated is not None
        assert updated.status == ConnectionStatus.REVOKED

        # Act - transition from REVOKED back to CONNECTED
        updated2 = user_connection_service.update(
            db,
            connection.id,
            UserConnectionUpdate(status=ConnectionStatus.ACTIVE),
        )

        # Assert
        assert updated2 is not None
        assert updated2.status == ConnectionStatus.ACTIVE


class TestEnsureSdkConnection:
    """Test SDK connection creation and its connection.created emission."""

    def test_creates_connection_and_emits(self, db: Session) -> None:
        """First upload for a user should create the connection and emit."""
        user = UserFactory()

        with patch("app.services.user_connection_service.on_connection_created", autospec=True) as emit:
            connection = user_connection_service.ensure_sdk_connection(db, user.id, "apple")

        assert connection.provider == "apple"
        assert connection.status == ConnectionStatus.ACTIVE
        assert connection.access_token is None
        emit.assert_called_once()
        kwargs = emit.call_args.kwargs
        assert kwargs["provider"] == "apple"
        assert kwargs["user_id"] == user.id
        assert kwargs["connection_id"] == connection.id
        # connected_at must come from the row, not now(): it feeds the idempotency key
        assert kwargs["connected_at"] == connection.created_at.isoformat()

    def test_existing_active_connection_does_not_emit(self, db: Session) -> None:
        """Subsequent batches must stay silent -- this runs on every upload."""
        user = UserFactory()
        UserConnectionFactory(user=user, provider="apple", status=ConnectionStatus.ACTIVE)

        with patch("app.services.user_connection_service.on_connection_created", autospec=True) as emit:
            user_connection_service.ensure_sdk_connection(db, user.id, "apple")

        emit.assert_not_called()

    def test_reactivates_revoked_connection_and_emits(self, db: Session) -> None:
        """A revoked connection coming back is a state change worth relaying."""
        user = UserFactory()
        UserConnectionFactory(user=user, provider="apple", status=ConnectionStatus.REVOKED)

        with patch("app.services.user_connection_service.on_connection_created", autospec=True) as emit:
            connection = user_connection_service.ensure_sdk_connection(db, user.id, "apple")

        assert connection.status == ConnectionStatus.ACTIVE
        emit.assert_called_once()
        # updated_at, so the idempotency key differs from the original creation
        assert emit.call_args.kwargs["connected_at"] == connection.updated_at.isoformat()

    def test_repeated_calls_emit_once_with_stable_key(self, db: Session) -> None:
        """Retries of the Celery task must not produce a second event."""
        user = UserFactory()

        with patch("app.services.user_connection_service.on_connection_created", autospec=True) as emit:
            first = user_connection_service.ensure_sdk_connection(db, user.id, "apple")
            for _ in range(3):
                user_connection_service.ensure_sdk_connection(db, user.id, "apple")

        assert emit.call_count == 1
        assert emit.call_args.kwargs["connected_at"] == first.created_at.isoformat()

    def test_connection_created_by_concurrent_batch_is_reused(self, db: Session, mocker: MockerFixture) -> None:
        """A first batch that loses the insert to another batch of the same user must not fail."""
        user = UserFactory()
        concurrent = UserConnectionFactory(user=user, provider="health_connect", status=ConnectionStatus.ACTIVE)
        # The lookup ran just before the other batch committed its connection.
        mocker.patch.object(user_connection_service.crud, "get_by_user_and_provider", side_effect=[None, concurrent])
        emit = mocker.patch("app.services.user_connection_service.on_connection_created", autospec=True)

        connection = user_connection_service.ensure_sdk_connection(db, user.id, "health_connect")

        assert connection.id == concurrent.id
        emit.assert_not_called()

    def test_concurrent_connection_revoked_before_it_is_read_is_reactivated(
        self, db: Session, mocker: MockerFixture
    ) -> None:
        """A disconnect can land between the lost insert and the read; the batch reactivates it as usual."""
        user = UserFactory()
        revoked = UserConnectionFactory(user=user, provider="health_connect", status=ConnectionStatus.REVOKED)
        mocker.patch.object(user_connection_service.crud, "get_by_user_and_provider", side_effect=[None, revoked])
        emit = mocker.patch("app.services.user_connection_service.on_connection_created", autospec=True)

        connection = user_connection_service.ensure_sdk_connection(db, user.id, "health_connect")

        assert connection.id == revoked.id
        assert connection.status == ConnectionStatus.ACTIVE
        emit.assert_called_once()


class TestUserConnectionServiceDeregisterFromProvider:
    """Deregistration must use a valid token, refreshing a stale one first."""

    def test_refreshes_expired_token_before_deregistering(self, db: Session) -> None:
        user = UserFactory()
        connection = UserConnectionFactory(
            user=user,
            provider="garmin",
            access_token="stale",
            token_expires_at=datetime.now(timezone.utc) - timedelta(days=30),
        )
        oauth = create_autospec(BaseOAuthTemplate, instance=True)
        oauth.refresh_access_token.return_value.access_token = "fresh"

        user_connection_service.deregister_from_provider(db, user.id, "garmin", oauth)

        # The disconnect revokes the connection itself, with its own webhook
        oauth.refresh_access_token.assert_called_once_with(
            db, user.id, connection.refresh_token, revoke_on_failure=False
        )
        oauth.deregister_user.assert_called_once_with("fresh", provider_user_id=connection.provider_user_id)

    def test_uses_stored_token_when_still_valid(self, db: Session) -> None:
        user = UserFactory()
        connection = UserConnectionFactory(
            user=user,
            provider="garmin",
            access_token="valid",
            token_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )
        oauth = create_autospec(BaseOAuthTemplate, instance=True)

        user_connection_service.deregister_from_provider(db, user.id, "garmin", oauth)

        oauth.refresh_access_token.assert_not_called()
        oauth.deregister_user.assert_called_once_with("valid", provider_user_id=connection.provider_user_id)

    def test_refresh_failure_skips_deregistration_without_raising(self, db: Session) -> None:
        user = UserFactory()
        UserConnectionFactory(
            user=user,
            provider="garmin",
            token_expires_at=datetime.now(timezone.utc) - timedelta(days=30),
        )
        oauth = create_autospec(BaseOAuthTemplate, instance=True)
        oauth.refresh_access_token.side_effect = RuntimeError("refresh rejected")

        user_connection_service.deregister_from_provider(db, user.id, "garmin", oauth)

        oauth.deregister_user.assert_not_called()

    def test_expired_token_without_refresh_token_is_left_for_the_disconnect_to_revoke(self, db: Session) -> None:
        """Revoking here would leave the disconnect nothing to update, so user_disconnected would never go out."""
        user = UserFactory()
        connection = UserConnectionFactory(
            user=user,
            provider="garmin",
            refresh_token=None,
            token_expires_at=datetime.now(timezone.utc) - timedelta(days=30),
        )
        oauth = create_autospec(BaseOAuthTemplate, instance=True)

        user_connection_service.deregister_from_provider(db, user.id, "garmin", oauth)

        oauth.revoke_connection.assert_not_called()
        oauth.deregister_user.assert_not_called()
        db.refresh(connection)
        assert connection.status == ConnectionStatus.ACTIVE


class TestHistoricalStartOnConnect:
    """On reconnect only the gap since the last sync is backfilled."""

    def _hold_data(self, user_id: UUID, provider: str, db: Session) -> None:
        now = datetime.now(timezone.utc)
        data_type_coverage_repository.record(
            db, [CoverageSpan(user_id, provider, "heart_rate", DataTypeKind.SERIES, now - timedelta(days=60), now)]
        )

    def test_stamp_returns_replaced_value(self, db: Session) -> None:
        last = datetime.now(timezone.utc) - timedelta(days=5)
        connection = UserConnectionFactory(provider="oura", last_synced_at=last)

        previous = user_connection_service.stamp_last_synced_at(db, connection.user_id, "oura")

        assert previous == last
        assert connection.last_synced_at > last

    def test_reconnect_with_held_data_starts_at_last_sync(self, db: Session) -> None:
        user = UserFactory()
        self._hold_data(user.id, "oura", db)
        last = datetime.now(timezone.utc) - timedelta(days=5)

        with patch("app.services.user_connection_service.settings.pull_sync_lookback", timedelta(days=1)):
            start = user_connection_service.historical_start_on_connect(db, user.id, "oura", last, days=90)

        assert start == last - timedelta(days=1)

    def test_gap_longer_than_window_is_clamped(self, db: Session) -> None:
        user = UserFactory()
        self._hold_data(user.id, "oura", db)
        last = datetime.now(timezone.utc) - timedelta(days=200)

        before = datetime.now(timezone.utc)
        start = user_connection_service.historical_start_on_connect(db, user.id, "oura", last, days=90)

        assert before - timedelta(days=90) <= start <= datetime.now(timezone.utc) - timedelta(days=90)

    def test_no_held_data_uses_full_window(self, db: Session) -> None:
        user = UserFactory()
        self._hold_data(user.id, "whoop", db)
        last = datetime.now(timezone.utc) - timedelta(days=5)

        before = datetime.now(timezone.utc)
        start = user_connection_service.historical_start_on_connect(db, user.id, "oura", last, days=90)

        assert before - timedelta(days=90) <= start <= datetime.now(timezone.utc) - timedelta(days=90)

    def test_first_connect_uses_full_window(self, db: Session) -> None:
        user = UserFactory()

        before = datetime.now(timezone.utc)
        start = user_connection_service.historical_start_on_connect(db, user.id, "oura", None, days=90)

        assert before - timedelta(days=90) <= start <= datetime.now(timezone.utc) - timedelta(days=90)
