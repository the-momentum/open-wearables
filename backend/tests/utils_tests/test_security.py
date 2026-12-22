"""
Tests for security utility functions.

Tests JWT token creation (developer and SDK user tokens), password hashing, and password verification.
"""

from datetime import datetime, timedelta, timezone

import pytest
from jose import JWTError, jwt

from app.config import settings
from app.utils.security import create_access_token, get_password_hash, verify_password


class TestCreateAccessToken:
    """Test suite for create_access_token function."""

    def test_create_access_token_with_default_expiry(self) -> None:
        """Test creating access token with default expiration time."""
        # Arrange
        subject = "test-user-id-12345"

        # Act
        token = create_access_token(subject=subject)

        # Assert
        assert token is not None
        assert isinstance(token, str)

        # Decode and verify payload
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
        assert payload["sub"] == subject
        assert "exp" in payload

        # Verify expiration is in the future
        exp_timestamp = payload["exp"]
        exp_datetime = datetime.fromtimestamp(exp_timestamp, tz=timezone.utc)
        assert exp_datetime > datetime.now(timezone.utc)

    def test_create_access_token_with_custom_expiry(self) -> None:
        """Test creating access token with custom expiration delta."""
        # Arrange
        subject = "test-user-id-67890"
        custom_expiry = timedelta(minutes=15)

        # Act
        token = create_access_token(subject=subject, expires_delta=custom_expiry)

        # Assert
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
        assert payload["sub"] == subject

        # Verify custom expiration time
        exp_timestamp = payload["exp"]
        exp_datetime = datetime.fromtimestamp(exp_timestamp, tz=timezone.utc)
        expected_exp = datetime.now(timezone.utc) + custom_expiry

        # Allow 5 seconds difference for test execution time
        time_diff = abs((exp_datetime - expected_exp).total_seconds())
        assert time_diff < 5

    def test_create_access_token_with_uuid_subject(self) -> None:
        """Test creating access token with UUID as subject."""
        # Arrange
        from uuid import uuid4

        subject = uuid4()

        # Act
        token = create_access_token(subject=subject)

        # Assert
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
        assert payload["sub"] == str(subject)

    def test_create_access_token_with_integer_subject(self) -> None:
        """Test creating access token with integer as subject."""
        # Arrange
        subject = 12345

        # Act
        token = create_access_token(subject=subject)

        # Assert
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
        assert payload["sub"] == str(subject)

    def test_create_access_token_with_short_expiry(self) -> None:
        """Test creating access token with very short expiration."""
        # Arrange
        subject = "test-user-short-expiry"
        short_expiry = timedelta(seconds=1)

        # Act
        token = create_access_token(subject=subject, expires_delta=short_expiry)

        # Assert
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
        exp_datetime = datetime.fromtimestamp(payload["exp"], tz=timezone.utc)

        # Should expire very soon
        time_until_expiry = (exp_datetime - datetime.now(timezone.utc)).total_seconds()
        assert 0 < time_until_expiry < 2

    def test_create_access_token_with_long_expiry(self) -> None:
        """Test creating access token with long expiration."""
        # Arrange
        subject = "test-user-long-expiry"
        long_expiry = timedelta(days=30)

        # Act
        token = create_access_token(subject=subject, expires_delta=long_expiry)

        # Assert
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
        exp_datetime = datetime.fromtimestamp(payload["exp"], tz=timezone.utc)

        # Should expire in approximately 30 days
        time_until_expiry = (exp_datetime - datetime.now(timezone.utc)).total_seconds()
        expected_seconds = long_expiry.total_seconds()
        assert abs(time_until_expiry - expected_seconds) < 5

    def test_create_access_token_uses_correct_algorithm(self) -> None:
        """Test that token is created with the correct algorithm."""
        # Arrange
        subject = "test-user-algorithm"

        # Act
        token = create_access_token(subject=subject)

        # Assert
        # Decode with correct algorithm should succeed
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
        assert payload["sub"] == subject

        # Decoding with wrong algorithm should fail
        with pytest.raises(JWTError):
            jwt.decode(token, settings.secret_key, algorithms=["HS512"])


class TestCreateAccessTokenExtraClaims:
    """SDK user tokens are developer tokens plus `scope` and `app_id` claims."""

    def test_sdk_token_carries_scope_and_app_id(self) -> None:
        """SDK token should carry the subject, scope=sdk and the app_id claim."""
        token = create_access_token(subject="user_456", scope="sdk", app_id="app_123")
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])

        assert payload["sub"] == "user_456"
        assert payload["scope"] == "sdk"
        assert payload["app_id"] == "app_123"

    def test_sdk_token_expires_after_configured_minutes(self) -> None:
        """SDK token should expire after settings.access_token_expire_minutes."""
        before = datetime.now(timezone.utc)
        token = create_access_token(subject="user_456", scope="sdk", app_id="app_123")
        after = datetime.now(timezone.utc)
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])

        exp = datetime.fromtimestamp(payload["exp"], tz=timezone.utc)
        assert before + timedelta(minutes=settings.access_token_expire_minutes - 1) < exp
        assert exp < after + timedelta(minutes=settings.access_token_expire_minutes + 1)

    def test_developer_token_has_no_extra_claims(self) -> None:
        """Developer token without extra claims should only carry sub and exp."""
        token = create_access_token(subject="developer_1")
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])

        assert set(payload) == {"sub", "exp"}

    def test_different_apps_and_users_get_distinct_claims(self) -> None:
        """Different users and apps should get their own sub and app_id claims."""
        token1 = create_access_token(subject="user_1", scope="sdk", app_id="app_1")
        token2 = create_access_token(subject="user_2", scope="sdk", app_id="app_2")
        payload1 = jwt.decode(token1, settings.secret_key, algorithms=[settings.algorithm])
        payload2 = jwt.decode(token2, settings.secret_key, algorithms=[settings.algorithm])

        assert (payload1["sub"], payload1["app_id"]) == ("user_1", "app_1")
        assert (payload2["sub"], payload2["app_id"]) == ("user_2", "app_2")

    def test_reserved_claims_cannot_be_overridden(self) -> None:
        """Passing sub or exp as an extra claim should raise ValueError."""
        with pytest.raises(ValueError, match="sub"):
            create_access_token(subject="user_456", sub="forged")
        with pytest.raises(ValueError, match="exp"):
            create_access_token(subject="user_456", exp="forged")


class TestPasswordHashing:
    """Test suite for password hashing and verification functions."""

    def test_get_password_hash_returns_bcrypt_format(self) -> None:
        """Test that password hash is in bcrypt format."""
        # Arrange
        password = "test_password_123"

        # Act
        hashed = get_password_hash(password)

        # Assert
        assert hashed != password
        assert hashed.startswith("$2b$")
        assert len(hashed) == 60

    def test_get_password_hash_different_for_same_password(self) -> None:
        """Test that hashing the same password twice produces different hashes."""
        # Arrange
        password = "test_password_123"

        # Act
        hash1 = get_password_hash(password)
        hash2 = get_password_hash(password)

        # Assert
        assert hash1 != hash2  # Different salts produce different hashes

    def test_verify_password_correct(self) -> None:
        """Test verifying correct password."""
        # Arrange
        password = "correct_password_123"
        hashed = get_password_hash(password)

        # Act
        result = verify_password(password, hashed)

        # Assert
        assert result is True

    def test_verify_password_incorrect(self) -> None:
        """Test verifying incorrect password."""
        # Arrange
        correct_password = "correct_password_123"
        wrong_password = "wrong_password_456"
        hashed = get_password_hash(correct_password)

        # Act
        result = verify_password(wrong_password, hashed)

        # Assert
        assert result is False

    def test_verify_password_empty_password(self) -> None:
        """Test verifying empty password."""
        # Arrange
        hashed = get_password_hash("some_password")

        # Act
        result = verify_password("", hashed)

        # Assert
        assert result is False

    def test_verify_password_case_sensitive(self) -> None:
        """Test that password verification is case-sensitive."""
        # Arrange
        password = "TestPassword123"
        hashed = get_password_hash(password)

        # Act
        result_uppercase = verify_password("TESTPASSWORD123", hashed)
        result_lowercase = verify_password("testpassword123", hashed)

        # Assert
        assert result_uppercase is False
        assert result_lowercase is False

    def test_verify_password_with_special_characters(self) -> None:
        """Test password verification with special characters."""
        # Arrange
        password = "P@ssw0rd!#$%^&*()"
        hashed = get_password_hash(password)

        # Act
        result = verify_password(password, hashed)

        # Assert
        assert result is True

    def test_verify_password_with_unicode(self) -> None:
        """Test password verification with unicode characters."""
        # Arrange
        password = "пароль🔒密码"
        hashed = get_password_hash(password)

        # Act
        result = verify_password(password, hashed)

        # Assert
        assert result is True

    def test_get_password_hash_with_long_password(self) -> None:
        """Test hashing very long password gets truncated to 72 bytes."""
        # Arrange
        password = "a" * 100  # 100 character password exceeds bcrypt's 72 byte limit

        # Act
        # The implementation truncates passwords longer than 72 bytes during hashing
        hashed = get_password_hash(password)

        # Assert
        assert hashed is not None
        # Only the first 72 characters should be hashed
        # Note: verify_password also needs truncation since bcrypt.checkpw has the same limit
        assert verify_password(password[:72], hashed)

    def test_get_password_hash_with_max_length_password(self) -> None:
        """Test hashing password at bcrypt's 72 byte limit."""
        # Note: bcrypt has a 72 byte limit
        # Arrange
        password = "x" * 72  # Exactly 72 bytes

        # Act
        hashed = get_password_hash(password)

        # Assert
        assert hashed is not None

    def test_get_password_hash_truncates_over_limit(self) -> None:
        """Test that passwords over 72 bytes are truncated."""
        # Arrange
        password_73 = "x" * 73
        password_72 = "x" * 72

        # Act
        hash_73 = get_password_hash(password_73)
        hash_72 = get_password_hash(password_72)

        # Assert - both should verify successfully with first 72 characters
        assert hash_73 is not None
        assert hash_72 is not None
        # The first 72 characters of both passwords are the same, so they should verify against each other
        assert verify_password(password_72, hash_73)
        assert verify_password(password_73[:72], hash_72)

    def test_verify_password_rejects_a_wrong_password_over_the_limit(self) -> None:
        """A wrong password longer than 72 bytes is rejected, not raised on."""
        assert not verify_password("x" * 200, get_password_hash("correct_password"))

    def test_verify_password_over_the_limit_checks_the_first_72_bytes(self) -> None:
        """A 100-byte password verifies, so does one with the same first 72 bytes; a different first byte doesn't."""
        password = "a" * 100
        hashed = get_password_hash(password)

        assert verify_password(password, hashed)
        assert verify_password("a" * 72 + "b" * 28, hashed)
        assert not verify_password("b" + "a" * 99, hashed)

    def test_hash_and_verify_cut_a_multibyte_character_the_same_way(self) -> None:
        """Byte 72 inside a 2-byte UTF-8 character: hashing and verifying cut it at the same byte."""
        password = "a" * 71 + "é" * 5  # the first "é" spans bytes 72 and 73

        assert verify_password(password, get_password_hash(password))


class TestPasswordWorkflow:
    """Integration tests for password hashing and verification workflow."""

    def test_full_password_workflow(self) -> None:
        """Test complete workflow: hash -> store -> verify."""
        # Arrange
        original_password = "user_password_123"

        # Act - Hash password (as done during user registration)
        hashed_password = get_password_hash(original_password)

        # Assert - Hashed password should be different from original
        assert hashed_password != original_password

        # Act - Verify correct password (as done during login)
        correct_verification = verify_password(original_password, hashed_password)

        # Assert
        assert correct_verification is True

        # Act - Verify incorrect password
        incorrect_verification = verify_password("wrong_password", hashed_password)

        # Assert
        assert incorrect_verification is False

    def test_multiple_users_same_password(self) -> None:
        """Test that same password for different users produces different hashes."""
        # Arrange
        password = "common_password_123"

        # Act
        user1_hash = get_password_hash(password)
        user2_hash = get_password_hash(password)

        # Assert - Hashes should be different (due to salt)
        assert user1_hash != user2_hash

        # Both should verify successfully
        assert verify_password(password, user1_hash) is True
        assert verify_password(password, user2_hash) is True
