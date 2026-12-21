"""A Garmin backfill chain that stops on a Garmin error releases the shared linked-account lock."""

from unittest.mock import patch
from uuid import UUID, uuid4

import pytest

from app.integrations.celery.tasks.garmin.backfill_timeout import _finalize_chain_stop
from app.integrations.redis_client import get_redis_client
from app.schemas.sync_status import SyncScope, SyncSource, SyncStage, SyncStatus
from app.services.providers.garmin.backfill_config import REDIS_TTL
from app.services.providers.garmin.backfill_state import _get_key, set_trace_id
from app.services.sync_coordination import (
    get_secondary_user_ids,
    register_secondary,
    store_primary_token,
    try_become_primary,
)

PROVIDER_USER_ID = "garmin-shared-account"
ERROR_MSG = "Historical data access not granted. User must re-authorize."


def _primary_lock_key() -> str:
    return f"linked_sync:garmin:{PROVIDER_USER_ID}:backfill:primary"


@pytest.fixture
def linked_backfill() -> tuple[UUID, UUID]:
    """Two OW profiles on one Garmin account: the primary runs the backfill, the secondary waits."""
    primary_id, secondary_id = uuid4(), uuid4()
    acquired, token, _ = try_become_primary("garmin", PROVIDER_USER_ID, primary_id, scope="backfill")
    assert acquired
    store_primary_token("garmin", PROVIDER_USER_ID, primary_id, token, scope="backfill")
    get_redis_client().setex(_get_key(str(primary_id), "shared_provider_user_id"), REDIS_TTL, PROVIDER_USER_ID)
    set_trace_id(str(secondary_id))
    register_secondary("garmin", PROVIDER_USER_ID, secondary_id, scope="backfill")
    return primary_id, secondary_id


def test_chain_stop_releases_shared_primary(linked_backfill: tuple[UUID, UUID]) -> None:
    primary_id, _ = linked_backfill
    redis = get_redis_client()
    assert redis.exists(_primary_lock_key())

    with patch("app.services.sync_status_service.emit_event", autospec=True):
        _finalize_chain_stop(str(primary_id), 0, ERROR_MSG)

    assert not redis.exists(_primary_lock_key())
    assert get_secondary_user_ids("garmin", PROVIDER_USER_ID, scope="backfill") == []
    assert not redis.exists(_get_key(str(primary_id), "shared_provider_user_id"))


def test_chain_stop_tells_secondaries_it_failed(linked_backfill: tuple[UUID, UUID]) -> None:
    primary_id, secondary_id = linked_backfill

    with patch("app.services.sync_status_service.emit_event", autospec=True) as emit_event:
        _finalize_chain_stop(str(primary_id), 0, ERROR_MSG)

    emit_event.assert_called_once()
    event = emit_event.call_args.kwargs
    assert event["user_id"] == secondary_id
    assert event["provider"] == "garmin"
    assert event["source"] == SyncSource.LINKED_ACCOUNT
    assert event["scope"] == SyncScope.HISTORICAL
    assert event["stage"] == SyncStage.FAILED
    assert event["status"] == SyncStatus.FAILED
    assert event["primary_user_id"] == primary_id
    assert event["error"] == ERROR_MSG


def test_chain_stop_without_linked_profiles_changes_nothing_else() -> None:
    """A user whose Garmin account is not shared has no shared primary; stopping must not need one."""
    user_id = str(uuid4())

    with patch("app.services.sync_status_service.emit_event", autospec=True) as emit_event:
        _finalize_chain_stop(user_id, 0, ERROR_MSG)

    emit_event.assert_not_called()
    assert not get_redis_client().exists(_get_key(user_id, "shared_provider_user_id"))
