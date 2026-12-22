"""
Tests for authentication endpoints.

Tests cover:
- POST /api/v1/auth/login - authentication
- POST /api/v1/auth/logout - session termination
- GET /api/v1/auth/me - current developer info
- PATCH /api/v1/auth/me - update current developer
- GET /api/v1/developers/{developer_id} - get developer by ID
- PATCH /api/v1/developers/{developer_id} - update developer by ID
- DELETE /api/v1/developers/{developer_id} - delete developer
"""

from unittest.mock import patch

import pytest
from dirty_equals import IsDatetime, IsStr
from fastapi.testclient import TestClient
from httpx import Response
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from app.config import DEFAULT_ADMIN_PASSWORD, settings
from app.integrations.redis_client import get_redis_client
from app.schemas.model_crud.user_management import DeveloperUpdate
from app.services import developer_service
from app.utils import login_throttle
from app.utils.config_utils import EnvironmentType
from app.utils.security import verify_password
from tests.factories import DeveloperFactory
from tests.utils import developer_auth_headers


def _login(client: TestClient, api_v1_prefix: str, email: str, password: str) -> Response:
    return client.post(f"{api_v1_prefix}/auth/login", data={"username": email, "password": password})


class TestLogin:
    """Tests for POST /api/v1/login."""

    def test_login_success(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test successful login with valid credentials."""
        # Arrange
        DeveloperFactory(email="test@example.com", password="test123")

        # Act
        response = client.post(
            f"{api_v1_prefix}/auth/login",
            data={"username": "test@example.com", "password": "test123"},
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data == {
            "access_token": IsStr(min_length=1),
            "refresh_token": IsStr(regex=r"rt-.*"),
            "token_type": "bearer",
            "expires_in": settings.access_token_expire_minutes * 60,
            "password_change": None,
        }

    def test_login_locked_after_failed_attempts(
        self, mocker: MockerFixture, client: TestClient, db: Session, api_v1_prefix: str
    ) -> None:
        mocker.patch.object(settings, "login_max_failed_attempts", 3)
        DeveloperFactory(email="test@example.com", password="test1234")

        statuses = [_login(client, api_v1_prefix, "Test@Example.com ", "wrong").status_code for _ in range(3)]
        locked = _login(client, api_v1_prefix, "test@example.com", "test1234")

        assert statuses == [401, 401, 401]
        assert locked.status_code == 429
        assert 0 < int(locked.headers["Retry-After"]) <= settings.login_lockout_seconds

    def test_login_locks_unknown_emails_too(
        self, mocker: MockerFixture, client: TestClient, db: Session, api_v1_prefix: str
    ) -> None:
        mocker.patch.object(settings, "login_max_failed_attempts", 3)
        statuses = [_login(client, api_v1_prefix, "nobody@example.com", "x").status_code for _ in range(4)]

        assert statuses == [401, 401, 401, 429]

    def test_login_success_resets_failed_attempts(
        self, mocker: MockerFixture, client: TestClient, db: Session, api_v1_prefix: str
    ) -> None:
        mocker.patch.object(settings, "login_max_failed_attempts", 3)
        DeveloperFactory(email="test@example.com", password="test1234")
        for _ in range(2):
            _login(client, api_v1_prefix, "test@example.com", "wrong")

        assert _login(client, api_v1_prefix, "test@example.com", "test1234").status_code == 200
        statuses = [_login(client, api_v1_prefix, "test@example.com", "wrong").status_code for _ in range(3)]

        assert statuses == [401, 401, 401]

    def test_login_attempts_in_flight_count_against_the_limit(self, mocker: MockerFixture) -> None:
        """Parallel requests are counted on arrival, so a burst can't outrun the limit."""
        mocker.patch.object(settings, "login_max_failed_attempts", 3)
        waits = [login_throttle.count_attempt("test@example.com") for _ in range(4)]

        assert waits[:3] == [0, 0, 0]
        assert 0 < waits[3] <= settings.login_lockout_seconds

    def test_login_counter_without_expiry_gets_one(self) -> None:
        get_redis_client().set("login_attempts:test@example.com", 1)

        login_throttle.count_attempt("test@example.com")

        assert 0 < get_redis_client().ttl("login_attempts:test@example.com") <= settings.login_lockout_seconds

    def test_login_invalid_password(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test login fails with incorrect password."""
        # Arrange
        DeveloperFactory(email="test@example.com", password="correct_password")

        # Act
        response = client.post(
            f"{api_v1_prefix}/auth/login",
            data={"username": "test@example.com", "password": "wrong_password"},
        )

        # Assert
        assert response.status_code == 401
        data = response.json()
        assert data["detail"] == "Incorrect email or password"

    def test_login_over_72_byte_password_existing_user(
        self, client: TestClient, db: Session, api_v1_prefix: str
    ) -> None:
        """Test an over-72-byte wrong password for an existing account gets 401, like an unknown email."""
        # Arrange
        DeveloperFactory(email="test@example.com", password="correct_password")

        # Act
        known = _login(client, api_v1_prefix, "test@example.com", "x" * 200)
        unknown = _login(client, api_v1_prefix, "nonexistent@example.com", "x" * 200)

        # Assert
        assert known.status_code == 401
        assert known.json()["detail"] == "Incorrect email or password"
        assert unknown.status_code == known.status_code

    def test_login_with_over_72_byte_password(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test a developer whose password is over 72 bytes can log in with it."""
        # Arrange
        password = "long-password-" * 10
        DeveloperFactory(email="test@example.com", password=password)

        # Act
        response = _login(client, api_v1_prefix, "test@example.com", password)

        # Assert
        assert response.status_code == 200

    def test_login_nonexistent_user(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test login fails for non-existent user."""
        # Act
        response = client.post(
            f"{api_v1_prefix}/auth/login",
            data={"username": "nonexistent@example.com", "password": "anypassword"},
        )

        # Assert
        assert response.status_code == 401
        data = response.json()
        assert data["detail"] == "Incorrect email or password"

    def test_login_missing_username(self, client: TestClient, api_v1_prefix: str) -> None:
        """Test login fails with missing username."""
        # Act
        response = client.post(
            f"{api_v1_prefix}/auth/login",
            data={"password": "test123"},
        )

        # Assert
        assert response.status_code in [400, 401, 422]

    def test_login_missing_password(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test login fails with missing password."""
        # Arrange
        DeveloperFactory(email="test@example.com", password="test123")

        # Act
        response = client.post(
            f"{api_v1_prefix}/auth/login",
            data={"username": "test@example.com"},
        )

        # Assert
        assert response.status_code in [400, 401, 422]

    def test_login_empty_credentials(self, client: TestClient, api_v1_prefix: str) -> None:
        """Test login fails with empty credentials."""
        # Act
        response = client.post(
            f"{api_v1_prefix}/auth/login",
            data={"username": "", "password": ""},
        )

        # Assert
        assert response.status_code == 401

    def test_login_with_own_password_needs_no_change(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        # Arrange
        DeveloperFactory(email="test@example.com", password="test123")

        # Act
        response = client.post(
            f"{api_v1_prefix}/auth/login",
            data={"username": "test@example.com", "password": "test123"},
        )

        # Assert
        assert response.status_code == 200
        assert response.json()["password_change"] is None

    def test_login_with_default_password_recommends_a_change_outside_production(
        self, client: TestClient, db: Session, api_v1_prefix: str
    ) -> None:
        # Arrange
        DeveloperFactory(email="admin@admin.com", password=DEFAULT_ADMIN_PASSWORD)

        # Act
        with patch.object(settings, "environment", EnvironmentType.LOCAL):
            response = client.post(
                f"{api_v1_prefix}/auth/login",
                data={"username": "admin@admin.com", "password": DEFAULT_ADMIN_PASSWORD},
            )

        # Assert
        assert response.status_code == 200
        assert response.json()["password_change"] == "recommended"

    @pytest.mark.parametrize("email", ["admin@admin.com", "nobody@example.com"])
    def test_login_with_default_password_is_refused_in_production(
        self, client: TestClient, db: Session, api_v1_prefix: str, email: str
    ) -> None:
        """No session at all, and the same answer whether or not the account exists."""
        # Arrange
        DeveloperFactory(email="admin@admin.com", password=DEFAULT_ADMIN_PASSWORD)

        # Act
        with patch.object(settings, "environment", EnvironmentType.PRODUCTION):
            response = client.post(
                f"{api_v1_prefix}/auth/login",
                data={"username": email, "password": DEFAULT_ADMIN_PASSWORD},
            )

        # Assert
        assert response.status_code == 403
        assert "ADMIN_PASSWORD" in response.json()["detail"]
        assert "access_token" not in response.json()


class TestLogout:
    """Tests for POST /api/v1/logout."""

    def test_logout_success(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test successful logout with valid token."""
        # Arrange
        developer = DeveloperFactory(email="test@example.com", password="test123")
        headers = developer_auth_headers(developer.id)

        # Act
        response = client.post(f"{api_v1_prefix}/auth/logout", headers=headers)

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["message"] == "Successfully logged out"

    def test_logout_unauthorized(self, client: TestClient, api_v1_prefix: str) -> None:
        """Test logout fails without authentication."""
        # Act
        response = client.post(f"{api_v1_prefix}/auth/logout")

        # Assert
        assert response.status_code == 401

    def test_logout_invalid_token(self, client: TestClient, api_v1_prefix: str) -> None:
        """Test logout fails with invalid token."""
        # Act
        response = client.post(
            f"{api_v1_prefix}/auth/logout",
            headers={"Authorization": "Bearer invalid_token"},
        )

        # Assert
        assert response.status_code == 401


class TestChangePassword:
    """Tests for POST /api/v1/auth/change-password."""

    def test_change_password_success(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test successful password change with valid data."""
        # Arrange
        developer = DeveloperFactory(password="OldPassword123")
        headers = developer_auth_headers(developer.id)
        payload = {
            "current_password": "OldPassword123",
            "new_password": "NewPassword456",
            "confirm_password": "NewPassword456",
        }

        # Act
        response = client.post(f"{api_v1_prefix}/auth/change-password", json=payload, headers=headers)

        # Assert
        assert response.status_code == 200
        assert response.json()["message"] == "Password updated successfully"

    def test_change_password_invalid_current(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test failure when the current password is wrong."""
        developer = DeveloperFactory(password="CorrectOld123")
        headers = developer_auth_headers(developer.id)
        payload = {
            "current_password": "WrongOld123",
            "new_password": "NewPassword789",
            "confirm_password": "NewPassword789",
        }

        response = client.post(f"{api_v1_prefix}/auth/change-password", json=payload, headers=headers)

        assert response.status_code == 400
        assert response.json()["detail"] == "Incorrect current password"

    def test_change_password_mismatch(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test failure when new_password and confirm_password do not match."""
        developer = DeveloperFactory(password="OldPassword123")
        headers = developer_auth_headers(developer.id)
        payload = {
            "current_password": "OldPassword123",
            "new_password": "NewPassword123",
            "confirm_password": "DifferentPassword123",
        }

        response = client.post(f"{api_v1_prefix}/auth/change-password", json=payload, headers=headers)

        assert response.status_code == 422
        assert "The confirmation password does not match" in str(response.json())

    def test_change_password_too_short(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test failure when new_password is too short."""
        developer = DeveloperFactory(password="OldPassword123")
        headers = developer_auth_headers(developer.id)
        payload = {
            "current_password": "OldPassword123",
            "new_password": "short",
            "confirm_password": "short",
        }

        response = client.post(f"{api_v1_prefix}/auth/change-password", json=payload, headers=headers)

        assert response.status_code == 422


class TestGetCurrentDeveloper:
    """Tests for GET /api/v1/me."""

    def test_get_current_developer_success(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test getting current developer info with valid authentication."""
        # Arrange
        developer = DeveloperFactory(email="test@example.com", password="test123")
        headers = developer_auth_headers(developer.id)

        # Act
        response = client.get(f"{api_v1_prefix}/auth/me", headers=headers)

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data == {
            "id": str(developer.id),
            "first_name": None,
            "last_name": None,
            "email": "test@example.com",
            "created_at": IsDatetime(iso_string=True),
            "updated_at": IsDatetime(iso_string=True),
        }

    def test_get_current_developer_unauthorized(self, client: TestClient, api_v1_prefix: str) -> None:
        """Test getting current developer fails without authentication."""
        # Act
        response = client.get(f"{api_v1_prefix}/auth/me")

        # Assert
        assert response.status_code == 401

    def test_get_current_developer_invalid_token(self, client: TestClient, api_v1_prefix: str) -> None:
        """Test getting current developer fails with invalid token."""
        # Act
        response = client.get(
            f"{api_v1_prefix}/auth/me",
            headers={"Authorization": "Bearer invalid_token"},
        )

        # Assert
        assert response.status_code == 401


class TestUpdateCurrentDeveloper:
    """Tests for PATCH /api/v1/me."""

    def test_update_current_developer_email(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test updating current developer's email."""
        # Arrange
        developer = DeveloperFactory(email="old@example.com", password="test123")
        headers = developer_auth_headers(developer.id)
        payload = {"email": "new@example.com"}

        # Act
        response = client.patch(f"{api_v1_prefix}/auth/me", json=payload, headers=headers)

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["email"] == "new@example.com"
        assert data["id"] == str(developer.id)

        # Verify in database
        db.refresh(developer)
        assert developer.email == "new@example.com"

    def test_update_current_developer_password(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test updating current developer's password."""
        # Arrange
        developer = DeveloperFactory(email="test@example.com", password="old_password")
        headers = developer_auth_headers(developer.id)
        payload = {"password": "new_password123"}

        # Act
        response = client.patch(f"{api_v1_prefix}/auth/me", json=payload, headers=headers)

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["id"] == str(developer.id)

        # Verify in database
        db.refresh(developer)
        assert verify_password("new_password123", developer.hashed_password)

    def test_update_current_developer_both_fields(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test updating both email and password."""
        # Arrange
        developer = DeveloperFactory(email="old@example.com", password="old_password")
        headers = developer_auth_headers(developer.id)
        payload = {"email": "new@example.com", "password": "new_password123"}

        # Act
        response = client.patch(f"{api_v1_prefix}/auth/me", json=payload, headers=headers)

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["email"] == "new@example.com"

        # Verify in database
        db.refresh(developer)
        assert developer.email == "new@example.com"
        assert verify_password("new_password123", developer.hashed_password)

    def test_update_current_developer_empty_payload(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test updating with empty payload."""
        # Arrange
        developer = DeveloperFactory(email="test@example.com", password="test123")
        headers = developer_auth_headers(developer.id)
        payload = {}

        # Act
        response = client.patch(f"{api_v1_prefix}/auth/me", json=payload, headers=headers)

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["email"] == "test@example.com"

    def test_update_current_developer_invalid_email(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test updating with invalid email format."""
        # Arrange
        developer = DeveloperFactory(email="test@example.com", password="test123")
        headers = developer_auth_headers(developer.id)
        payload = {"email": "not-an-email"}

        # Act
        response = client.patch(f"{api_v1_prefix}/auth/me", json=payload, headers=headers)

        # Assert
        assert response.status_code == 422

    def test_update_current_developer_short_password(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test updating with password that's too short."""
        # Arrange
        developer = DeveloperFactory(email="test@example.com", password="test123")
        headers = developer_auth_headers(developer.id)
        payload = {"password": "short"}

        # Act
        response = client.patch(f"{api_v1_prefix}/auth/me", json=payload, headers=headers)

        # Assert
        assert response.status_code == 422

    def test_update_current_developer_unauthorized(self, client: TestClient, api_v1_prefix: str) -> None:
        """Test updating current developer fails without authentication."""
        # Act
        response = client.patch(f"{api_v1_prefix}/auth/me", json={"email": "new@example.com"})

        # Assert
        assert response.status_code == 401


class TestGetDeveloperById:
    """Tests for GET /api/v1/developers/{developer_id}."""

    def test_get_developer_by_id_success(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test getting developer by ID with valid authentication."""
        # Arrange
        auth_developer = DeveloperFactory(email="auth@example.com", password="test123")
        target_developer = DeveloperFactory(email="target@example.com", password="test123")
        headers = developer_auth_headers(auth_developer.id)

        # Act
        response = client.get(f"{api_v1_prefix}/developers/{target_developer.id}", headers=headers)

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["id"] == str(target_developer.id)
        assert data["email"] == "target@example.com"

    def test_get_developer_by_id_not_found(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test getting non-existent developer raises ResourceNotFoundError."""

        # Arrange
        developer = DeveloperFactory(email="test@example.com", password="test123")
        headers = developer_auth_headers(developer.id)
        fake_id = "00000000-0000-0000-0000-000000000000"

        # Act
        response = client.get(f"{api_v1_prefix}/developers/{fake_id}", headers=headers)

        # Assert
        assert response.status_code == 404

    def test_get_developer_by_id_invalid_uuid(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test getting developer with invalid UUID format."""
        # Arrange
        developer = DeveloperFactory(email="test@example.com", password="test123")
        headers = developer_auth_headers(developer.id)

        # Act
        response = client.get(f"{api_v1_prefix}/developers/not-a-uuid", headers=headers)

        # Assert
        assert response.status_code == 422

    def test_get_developer_by_id_unauthorized(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test getting developer by ID fails without authentication."""
        # Arrange
        developer = DeveloperFactory(email="test@example.com", password="test123")

        # Act
        response = client.get(f"{api_v1_prefix}/developers/{developer.id}")

        # Assert
        assert response.status_code == 401


class TestUpdateDeveloperById:
    """Tests for PATCH /api/v1/developers/{developer_id}."""

    def test_update_own_developer_success(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """A developer can update their own account through the by-ID endpoint."""
        # Arrange
        developer = DeveloperFactory(email="me@example.com", password="test123")
        headers = developer_auth_headers(developer.id)
        payload = {"email": "updated@example.com"}

        # Act
        response = client.patch(
            f"{api_v1_prefix}/developers/{developer.id}",
            json=payload,
            headers=headers,
        )

        # Assert
        assert response.status_code == 200
        assert response.json()["email"] == "updated@example.com"
        db.refresh(developer)
        assert developer.email == "updated@example.com"

    def test_update_other_developer_forbidden(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Developers have no roles, so nobody may edit another developer's account."""
        # Arrange
        attacker = DeveloperFactory(email="attacker@example.com", password="test123")
        victim = DeveloperFactory(email="victim@example.com", password="test123")
        headers = developer_auth_headers(attacker.id)
        payload = {"email": "hijacked@example.com"}

        # Act
        response = client.patch(
            f"{api_v1_prefix}/developers/{victim.id}",
            json=payload,
            headers=headers,
        )

        # Assert
        assert response.status_code == 403
        db.refresh(victim)
        assert victim.email == "victim@example.com"

    def test_update_other_developer_password_does_not_take_over_account(
        self, client: TestClient, db: Session, api_v1_prefix: str
    ) -> None:
        """Regression: cross-account PATCH must not change the victim's password."""
        # Arrange
        attacker = DeveloperFactory(email="attacker@example.com", password="test123")
        victim = DeveloperFactory(email="victim@example.com", password="victim-original")
        headers = developer_auth_headers(attacker.id)

        # Act
        response = client.patch(
            f"{api_v1_prefix}/developers/{victim.id}",
            json={"password": "AttackerControlled1!"},
            headers=headers,
        )

        # Assert
        assert response.status_code == 403
        victim_login = client.post(
            f"{api_v1_prefix}/auth/login",
            data={"username": "victim@example.com", "password": "victim-original"},
        )
        assert victim_login.status_code == 200
        attacker_login = client.post(
            f"{api_v1_prefix}/auth/login",
            data={"username": "victim@example.com", "password": "AttackerControlled1!"},
        )
        assert attacker_login.status_code == 401

    def test_update_developer_by_id_not_found(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """An unknown ID is not the caller's own ID, so it is rejected without revealing existence."""

        # Arrange
        developer = DeveloperFactory(email="test@example.com", password="test123")
        headers = developer_auth_headers(developer.id)
        fake_id = "00000000-0000-0000-0000-000000000000"
        payload = {"email": "updated@example.com"}

        # Act
        response = client.patch(f"{api_v1_prefix}/developers/{fake_id}", json=payload, headers=headers)

        # Assert
        assert response.status_code == 403

    def test_update_developer_by_id_unauthorized(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test updating developer by ID fails without authentication."""
        # Arrange
        developer = DeveloperFactory(email="test@example.com", password="test123")
        payload = {"email": "updated@example.com"}

        # Act
        response = client.patch(f"{api_v1_prefix}/developers/{developer.id}", json=payload)

        # Assert
        assert response.status_code == 401

    def test_update_developer_by_id_invalid_data(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test updating developer with invalid data."""
        # Arrange
        developer = DeveloperFactory(email="me@example.com", password="test123")
        headers = developer_auth_headers(developer.id)
        payload = {"email": "not-an-email", "password": "short"}

        # Act
        response = client.patch(
            f"{api_v1_prefix}/developers/{developer.id}",
            json=payload,
            headers=headers,
        )

        # Assert
        assert response.status_code == 422


class TestDeleteDeveloperById:
    """Tests for DELETE /api/v1/developers/{developer_id}."""

    def test_delete_developer_by_id_success(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test deleting developer by ID."""
        # Arrange
        auth_developer = DeveloperFactory(email="auth@example.com", password="test123")
        target_developer = DeveloperFactory(email="target@example.com", password="test123")
        headers = developer_auth_headers(auth_developer.id)
        target_id = target_developer.id

        # Act
        response = client.delete(f"{api_v1_prefix}/developers/{target_id}", headers=headers)

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["id"] == str(target_id)
        assert data["email"] == "target@example.com"

        # Verify developer is deleted from database
        from app.services import developer_service

        deleted_developer = developer_service.get(db, target_id, raise_404=False)
        assert deleted_developer is None

    def test_delete_developer_by_id_not_found(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test deleting non-existent developer raises ResourceNotFoundError."""

        # Arrange
        developer = DeveloperFactory(email="test@example.com", password="test123")
        headers = developer_auth_headers(developer.id)
        fake_id = "00000000-0000-0000-0000-000000000000"

        # Act
        response = client.delete(f"{api_v1_prefix}/developers/{fake_id}", headers=headers)

        # Assert
        assert response.status_code == 404

    def test_delete_developer_by_id_unauthorized(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test deleting developer fails without authentication."""
        # Arrange
        developer = DeveloperFactory(email="test@example.com", password="test123")

        # Act
        response = client.delete(f"{api_v1_prefix}/developers/{developer.id}")

        # Assert
        assert response.status_code == 401

    def test_delete_developer_by_id_invalid_uuid(self, client: TestClient, db: Session, api_v1_prefix: str) -> None:
        """Test deleting developer with invalid UUID format."""
        # Arrange
        developer = DeveloperFactory(email="test@example.com", password="test123")
        headers = developer_auth_headers(developer.id)

        # Act
        response = client.delete(f"{api_v1_prefix}/developers/not-a-uuid", headers=headers)

        # Assert
        assert response.status_code == 422


class TestPasswordChangeRevokesRefreshTokens:
    """Changing a developer's password must invalidate refresh tokens issued before the change."""

    @staticmethod
    def _login(client: TestClient, api_v1_prefix: str, email: str, password: str) -> str:
        response = client.post(f"{api_v1_prefix}/auth/login", data={"username": email, "password": password})
        assert response.status_code == 200
        return response.json()["refresh_token"]

    def test_change_password_revokes_existing_refresh_tokens(
        self, client: TestClient, db: Session, api_v1_prefix: str
    ) -> None:
        developer = DeveloperFactory(email="victim@example.com", password="OldPassword123")
        old_refresh_token = self._login(client, api_v1_prefix, "victim@example.com", "OldPassword123")
        headers = developer_auth_headers(developer.id)

        response = client.post(
            f"{api_v1_prefix}/auth/change-password",
            json={
                "current_password": "OldPassword123",
                "new_password": "NewPassword456",
                "confirm_password": "NewPassword456",
            },
            headers=headers,
        )
        assert response.status_code == 200

        response = client.post(f"{api_v1_prefix}/token/refresh", json={"refresh_token": old_refresh_token})
        assert response.status_code == 401
        assert response.json()["detail"] == "Invalid or revoked refresh token"

    def test_update_me_with_password_revokes_refresh_tokens(
        self, client: TestClient, db: Session, api_v1_prefix: str
    ) -> None:
        developer = DeveloperFactory(email="dev@example.com", password="OldPassword123")
        old_refresh_token = self._login(client, api_v1_prefix, "dev@example.com", "OldPassword123")

        response = client.patch(
            f"{api_v1_prefix}/auth/me",
            json={"password": "NewPassword456"},
            headers=developer_auth_headers(developer.id),
        )
        assert response.status_code == 200

        response = client.post(f"{api_v1_prefix}/token/refresh", json={"refresh_token": old_refresh_token})
        assert response.status_code == 401

    def test_service_level_password_update_revokes_refresh_tokens(
        self, client: TestClient, db: Session, api_v1_prefix: str
    ) -> None:
        """Any caller of update_developer_info (e.g. an administrative reset) must revoke tokens too."""
        developer = DeveloperFactory(email="dev@example.com", password="OldPassword123")
        old_refresh_token = self._login(client, api_v1_prefix, "dev@example.com", "OldPassword123")

        developer_service.update_developer_info(db, developer.id, DeveloperUpdate(password="NewPassword456"))

        response = client.post(f"{api_v1_prefix}/token/refresh", json={"refresh_token": old_refresh_token})
        assert response.status_code == 401

    def test_update_without_password_keeps_refresh_tokens(
        self, client: TestClient, db: Session, api_v1_prefix: str
    ) -> None:
        developer = DeveloperFactory(email="dev@example.com", password="OldPassword123")
        refresh_token = self._login(client, api_v1_prefix, "dev@example.com", "OldPassword123")

        response = client.patch(
            f"{api_v1_prefix}/auth/me",
            json={"first_name": "Renamed"},
            headers=developer_auth_headers(developer.id),
        )
        assert response.status_code == 200

        response = client.post(f"{api_v1_prefix}/token/refresh", json={"refresh_token": refresh_token})
        assert response.status_code == 200
        assert "access_token" in response.json()
