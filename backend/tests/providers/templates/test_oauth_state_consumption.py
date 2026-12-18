"""Tests for consuming the OAuth state on the provider callback."""

import json
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
import redis
from pytest_mock import MockerFixture

from app.schemas.model_crud.credentials import ProviderCredentials, ProviderEndpoints
from app.services.providers.templates.base_oauth import BaseOAuthTemplate
from app.utils.exceptions import InvalidInputError


class TestOAuth(BaseOAuthTemplate):
    """Concrete template, as the state handling needs no provider data."""

    @property
    def endpoints(self) -> ProviderEndpoints:
        """Return placeholder endpoints."""
        return MagicMock(spec=ProviderEndpoints)

    @property
    def credentials(self) -> ProviderCredentials:
        """Return placeholder credentials."""
        return MagicMock(spec=ProviderCredentials)


def _oauth(mocker: MockerFixture) -> tuple[TestOAuth, Any]:
    """Build a template whose Redis client is a mock."""
    client = MagicMock(spec=redis.Redis)
    mocker.patch("app.services.providers.templates.base_oauth.get_redis_client", return_value=client)
    return (
        TestOAuth(
            user_repo=MagicMock(),
            connection_repo=MagicMock(),
            provider_name="test",
            api_base_url="https://api.test.com",
        ),
        client,
    )


def _state(**overrides: Any) -> bytes:
    """Return a stored state payload."""
    return json.dumps({"user_id": str(uuid4()), "provider": "test", **overrides}).encode()


def test_validate_state_takes_the_state_in_one_command(mocker: MockerFixture) -> None:
    """Should read and drop the state with a single command."""
    oauth, client = _oauth(mocker)
    client.getdel.return_value = _state(code_verifier="verifier")

    state, code_verifier = oauth._validate_state("abc")

    client.getdel.assert_called_once_with("oauth_state:abc")
    client.get.assert_not_called()
    client.delete.assert_not_called()
    assert code_verifier == "verifier"
    assert state.provider == "test"


def test_validate_state_rejects_the_second_callback(mocker: MockerFixture) -> None:
    """Should refuse the repeat of a callback whose state is already taken."""
    oauth, client = _oauth(mocker)
    client.getdel.side_effect = [_state(), None]

    oauth._validate_state("abc")

    with pytest.raises(InvalidInputError):
        oauth._validate_state("abc")
    assert client.getdel.call_count == 2
