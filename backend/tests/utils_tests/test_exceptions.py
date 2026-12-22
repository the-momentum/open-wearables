"""
Tests for the domain exceptions and the IntegrityError translation.
"""

import re
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, IncompleteReadError, NoCredentialsError
from kombu.exceptions import OperationalError as BrokerError
from psycopg.errors import ForeignKeyViolation, NotNullViolation, ProgramLimitExceeded, QueryCanceled, UniqueViolation
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import OutOfMemoryError, ReadOnlyError
from sqlalchemy.exc import DataError, IntegrityError, OperationalError, StatementError

from app.utils.exceptions import (
    STATUS_CODE_NAMES,
    AppError,
    AuthenticationError,
    ConfigurationError,
    ConflictError,
    DatetimeParseError,
    InvalidCursorError,
    InvalidInputError,
    NotFoundError,
    PermissionDeniedError,
    ProviderError,
    ProviderNotConnectedError,
    ResourceNotFoundError,
    ServiceUnavailableError,
    UnsupportedProviderError,
    UpstreamError,
    app_error_from_integrity_error,
    is_provider_state_error,
    is_transient_error,
    public_error_text,
)
from app.utils.problem import status_code_name


class TestResourceNotFoundError:
    """Test suite for ResourceNotFoundError exception."""

    def test_init_with_entity_name_only(self) -> None:
        error = ResourceNotFoundError("User")

        assert error.entity_name == "User"
        assert error.detail == "User not found."

    def test_init_with_entity_name_and_int_id(self) -> None:
        error = ResourceNotFoundError("user", 123)

        assert error.entity_name == "user"
        assert error.detail == "User with ID: 123 not found."

    def test_init_with_entity_name_and_uuid_id(self) -> None:
        entity_id = uuid4()

        error = ResourceNotFoundError("device", entity_id)

        assert error.detail == f"Device with ID: {entity_id} not found."

    def test_init_with_none_id(self) -> None:
        error = ResourceNotFoundError("session", None)

        assert error.detail == "Session not found."

    def test_is_a_not_found_error(self) -> None:
        error = ResourceNotFoundError("user", 1)

        assert isinstance(error, NotFoundError)
        assert error.status_code == 404
        assert str(error) == error.detail


class TestStatusCodes:
    """Each category carries the HTTP status the global handler responds with."""

    @pytest.mark.parametrize(
        ("error", "status_code"),
        [
            (AppError("boom"), 500),
            (InvalidInputError("bad"), 400),
            (AuthenticationError("who?"), 401),
            (PermissionDeniedError("no"), 403),
            (NotFoundError("gone"), 404),
            (ConflictError("taken"), 409),
            (InvalidCursorError("abc"), 400),
            (DatetimeParseError("yesterday"), 400),
            (UnsupportedProviderError("apple", "historical sync"), 400),
        ],
    )
    def test_status_code(self, error: AppError, status_code: int) -> None:
        assert error.status_code == status_code
        assert error.is_client_error is (status_code < 500)

    def test_authentication_error_sends_a_bearer_challenge(self) -> None:
        assert AuthenticationError("who?").headers == {"WWW-Authenticate": "Bearer"}
        assert NotFoundError("gone").headers is None

    def test_datetime_parse_error_is_still_a_value_error(self) -> None:
        # pydantic validators turn a ValueError into a validation error
        assert isinstance(DatetimeParseError("yesterday"), ValueError)

    @pytest.mark.parametrize(
        "error_type",
        [
            AppError,
            InvalidInputError,
            AuthenticationError,
            PermissionDeniedError,
            NotFoundError,
            ConflictError,
            UpstreamError,
            ServiceUnavailableError,
        ],
    )
    def test_a_status_base_class_has_the_code_of_its_status(self, error_type: type[AppError]) -> None:
        """So a client sees the same code for a route's HTTPException and a service's error."""
        assert error_type.code == status_code_name(error_type.status_code)

    def test_details(self) -> None:
        assert InvalidCursorError("abc").detail == "Invalid cursor format: 'abc'. Expected 'timestamp|id'."
        assert UnsupportedProviderError("apple", "historical sync").detail == (
            "Provider 'apple' does not support historical sync."
        )


def _integrity_error(orig_type: type[Exception], table_name: str | None) -> IntegrityError:
    orig = MagicMock(spec=orig_type)
    orig.diag.table_name = table_name
    orig.diag.message_detail = "Key (email)=(jane@example.com) already exists."
    return IntegrityError("stmt", {}, orig)


class TestAppErrorFromIntegrityError:
    def test_unique_violation_names_the_table(self) -> None:
        error = app_error_from_integrity_error(_integrity_error(UniqueViolation, "user_connection"))

        assert isinstance(error, ConflictError)
        assert error.detail == "User connection already exists."

    def test_unique_violation_never_echoes_the_values(self) -> None:
        error = app_error_from_integrity_error(_integrity_error(UniqueViolation, "user"))

        assert error is not None
        assert "jane@example.com" not in error.detail
        assert "email" not in error.detail

    def test_unique_violation_without_diagnostics(self) -> None:
        error = app_error_from_integrity_error(_integrity_error(UniqueViolation, None))

        assert isinstance(error, ConflictError)
        assert error.detail == "Resource already exists."

    def test_foreign_key_violation_is_invalid_input(self) -> None:
        error = app_error_from_integrity_error(_integrity_error(ForeignKeyViolation, "event_record"))

        assert isinstance(error, InvalidInputError)
        assert error.detail == "Referenced resource does not exist."

    def test_raw_psycopg_errors_are_translated_too(self) -> None:
        assert isinstance(app_error_from_integrity_error(ForeignKeyViolation("fk")), InvalidInputError)
        assert app_error_from_integrity_error(NotNullViolation("null")) is None

    def test_other_violations_are_not_the_clients_fault(self) -> None:
        exc = IntegrityError("stmt", {}, NotNullViolation("null value in column"))

        assert app_error_from_integrity_error(exc) is None


class TestProviderErrors:
    def test_label_spells_out_multi_word_providers(self) -> None:
        assert ProviderNotConnectedError("google_health").detail == "User is not connected to Google Health."
        assert ProviderError("garmin", upstream_status=500).detail == "Garmin API error (status 500)"

    @pytest.mark.parametrize("upstream_status", [400, 405, 415, 422])
    def test_a_refused_request_is_reported(self, upstream_status: int) -> None:
        """The provider refused what we sent: most likely our bug, e.g. after an API change."""
        error = ProviderError("garmin", upstream_status=upstream_status)

        assert error.request_rejected
        assert not is_provider_state_error(error)

    @pytest.mark.parametrize("upstream_status", [None, 500, 502, 503])
    def test_an_outage_is_reported(self, upstream_status: int | None) -> None:
        """A provider that is down breaks syncs for all its users: Sentry is where we hear it first."""
        error = ProviderError("garmin", upstream_status=upstream_status)

        assert not error.request_rejected
        assert not is_provider_state_error(error)

    @pytest.mark.parametrize("upstream_status", [401, 403, 404, 409, 410, 412, 429])
    def test_an_answer_about_a_users_state_is_not(self, upstream_status: int) -> None:
        error = ProviderError("garmin", upstream_status=upstream_status)

        assert not error.request_rejected
        assert is_provider_state_error(error)

    def test_the_caller_can_mark_a_refusal_the_status_does_not_show(self) -> None:
        """e.g. Withings reports a bad request in the body of an HTTP 200, or a 404 from an
        endpoint with no per-user resource."""
        assert not is_provider_state_error(ProviderError("withings", request_rejected=True))
        assert not is_provider_state_error(ProviderError("withings", upstream_status=404, request_rejected=True))

    def test_storage_failures_are_reported(self) -> None:
        assert not is_provider_state_error(ServiceUnavailableError("Failed to complete upload: SlowDown"))
        assert not is_provider_state_error(ConfigurationError("S3 bucket not configured"))


class TestPublicErrorText:
    """A database error stored in sync history or sent in a webhook keeps no SQL, parameters or row values."""

    @pytest.mark.parametrize("error_class", [IntegrityError, DataError])
    def test_database_errors_keep_only_their_type(self, error_class: type[StatementError]) -> None:
        exc = error_class("INSERT INTO series_sample (value) VALUES (%(value)s)", {"value": 72}, Exception("dup 72"))

        text = public_error_text(exc)

        assert text == "Exception"
        assert "72" not in text
        assert "INSERT" not in text

    def test_other_errors_keep_their_message(self) -> None:
        assert public_error_text(ValueError("bad payload")) == "bad payload"


def _app_errors(cls: type[AppError] = AppError) -> list[type[AppError]]:
    return [cls, *(sub for direct in cls.__subclasses__() for sub in _app_errors(direct))]


class TestErrorCodes:
    """Codes are part of the API contract: one source, every specific one documented."""

    def test_a_class_with_a_status_and_no_code_gets_the_status_name(self) -> None:
        class GoneError(AppError):
            status_code = 410

        assert GoneError.code == "HTTP_410"
        assert NotFoundError.code == "NOT_FOUND"

    def test_every_specific_code_is_in_the_docs_table(self) -> None:
        table = (Path(__file__).parents[3] / "docs/api-reference/guides/error-handling.mdx").read_text()
        documented = set(re.findall(r"^\| `([A-Z_]+)` \|", table, re.M))
        # HTTP_<status>: a class defined in a test; WEBHOOK_VERIFICATION_FAILED goes to providers, not clients
        codes = {cls.code for cls in _app_errors() if not cls.code.startswith("HTTP_")}
        specific = codes - set(STATUS_CODE_NAMES.values()) - {"WEBHOOK_VERIFICATION_FAILED"}

        assert specific - documented == set()
        assert documented - specific - {"VALIDATION_ERROR", "INTERNAL_ERROR"} == set()


class TestIsTransientError:
    """Decides whether a task retries: only a failure a later attempt can get past."""

    @pytest.mark.parametrize(
        "exc",
        [
            pytest.param(OperationalError("SELECT 1", {}, Exception("deadlock detected")), id="database-operational"),
            pytest.param(RedisConnectionError("refused"), id="redis-down"),
            pytest.param(EndpointConnectionError(endpoint_url="http://s3"), id="s3-unreachable"),
            pytest.param(
                ClientError({"Error": {"Code": "InternalError"}, "ResponseMetadata": {"HTTPStatusCode": 500}}, "Get"),
                id="s3-5xx",
            ),
            pytest.param(
                ClientError({"Error": {"Code": "SlowDown"}, "ResponseMetadata": {"HTTPStatusCode": 503}}, "Put"),
                id="s3-throttled",
            ),
            pytest.param(ServiceUnavailableError("busy"), id="app-503"),
        ],
    )
    def test_retryable(self, exc: Exception) -> None:
        assert is_transient_error(exc) is True

    @pytest.mark.parametrize(
        "exc",
        [
            pytest.param(OutOfMemoryError("command not allowed when used memory > 'maxmemory'"), id="redis-full"),
            pytest.param(ReadOnlyError("can't write against a read only replica"), id="redis-failover"),
            pytest.param(BrokerError("connection refused"), id="task-not-queued"),
            pytest.param(OperationalError("SELECT 1", {}, QueryCanceled("timeout")), id="statement-timeout"),
            pytest.param(NoCredentialsError(), id="s3-no-credentials"),
            pytest.param(IncompleteReadError(actual_bytes=1, expected_bytes=2), id="s3-short-read"),
            *(
                pytest.param(
                    ClientError({"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}, "Get"),
                    id=f"s3-{code}",
                )
                for code, status in (("ExpiredToken", 400), ("AccessDenied", 403), ("InvalidAccessKeyId", 403))
            ),
        ],
    )
    def test_a_dependency_an_operator_has_to_fix_is_retryable(self, exc: Exception) -> None:
        assert is_transient_error(exc) is True

    @pytest.mark.parametrize(
        "exc",
        [
            pytest.param(IntegrityError("INSERT", {}, Exception("dup")), id="constraint"),
            pytest.param(
                ClientError({"Error": {"Code": "NoSuchKey"}, "ResponseMetadata": {"HTTPStatusCode": 404}}, "Get"),
                id="s3-missing-object",
            ),
            pytest.param(ConfigurationError("no bucket"), id="configuration"),
            pytest.param(InvalidInputError("bad"), id="client-error"),
            pytest.param(KeyError("x"), id="bug"),
            pytest.param(OperationalError("SELECT 1", {}, ProgramLimitExceeded("too big")), id="server-limit"),
            pytest.param(ProgramLimitExceeded("too big"), id="server-limit-raw"),
        ],
    )
    def test_not_retryable(self, exc: Exception) -> None:
        assert is_transient_error(exc) is False
