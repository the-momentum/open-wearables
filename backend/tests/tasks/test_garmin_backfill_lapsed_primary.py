"""A linked Garmin backfill only ever closes the secondary runs that were waiting on it."""

from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from app.integrations.celery.tasks.garmin.backfill_task import (
    _release_shared_backfill_primary,
    start_full_backfill,
    trigger_next_pending_type,
)
from app.integrations.celery.tasks.garmin.backfill_timeout import _finalize_chain_stop
from app.integrations.redis_client import get_redis_client
from app.repositories.sync_run_repository import SyncRunRepository
from app.schemas.sync_status import SyncStatus
from app.services.providers.garmin.backfill_state import _get_key
from app.services.sync_coordination import (
    register_secondary,
    release_primary_for_user,
    store_primary_outcome,
)
from tests.factories import UserConnectionFactory, UserFactory

MODULE = "app.integrations.celery.tasks.garmin.backfill_task"
PROVIDER_USER_ID = "garmin-shared-account"
LOCK_KEY = f"linked_sync:garmin:{PROVIDER_USER_ID}:backfill:primary"
ERROR_MSG = "Historical data access not granted. User must re-authorize."
CLOSED = (SyncStatus.SUCCESS, SyncStatus.FAILED)


@pytest.fixture
def emit_event(mocker: MockerFixture) -> MagicMock:
    return mocker.patch("app.services.sync_status_service.emit_event", autospec=True)


@pytest.fixture
def profiles(db: Session, mocker: MockerFixture, emit_event: MagicMock) -> list[UUID]:
    """Three OW profiles linked to one Garmin account; Celery hand-offs are not executed."""
    session = mocker.patch(f"{MODULE}.SessionLocal", autospec=True)
    session.return_value.__enter__.return_value = db
    session.return_value.__exit__.return_value = None
    mocker.patch(f"{MODULE}.trigger_backfill_for_type", autospec=True)
    users = [UserFactory() for _ in range(3)]
    for user in users:
        UserConnectionFactory(user=user, provider="garmin", provider_user_id=PROVIDER_USER_ID, scope=None)
    return [user.id for user in users]


def _runs(emit_event: MagicMock, *statuses: SyncStatus) -> list[tuple[UUID, str, SyncStatus]]:
    events = [call.kwargs for call in emit_event.call_args_list]
    return [(e["user_id"], e["run_id"], e["status"]) for e in events if e["status"] in statuses]


def _start(emit_event: MagicMock, user_id: UUID, expected_status: str) -> dict[UUID, str]:
    """Start a backfill and return the runs it opened, by user."""
    emit_event.reset_mock()
    assert start_full_backfill(str(user_id))["status"] == expected_status
    return {user: run_id for user, run_id, _ in _runs(emit_event, SyncStatus.IN_PROGRESS)}


def _stop_on_error(user_id: UUID) -> None:
    _finalize_chain_stop(str(user_id), 0, ERROR_MSG)


def _finish(user_id: UUID) -> None:
    _release_shared_backfill_primary(str(user_id), overall_status=SyncStatus.SUCCESS)


@pytest.mark.parametrize(
    ("end_backfill", "status"),
    [(_stop_on_error, SyncStatus.FAILED), (_finish, SyncStatus.SUCCESS)],
    ids=["error", "success"],
)
def test_lapsed_primary_leaves_its_replacement_alone(
    profiles: list[UUID],
    emit_event: MagicMock,
    end_backfill: Callable[[UUID], None],
    status: SyncStatus,
) -> None:
    first, second, waiting = profiles
    redis = get_redis_client()
    under_first = _start(emit_event, first, "started")
    redis.delete(LOCK_KEY)  # the 4 h lock lapses while the first backfill is still going
    _start(emit_event, second, "started")
    under_second = _start(emit_event, waiting, "secondary")
    second_lock = redis.get(LOCK_KEY)

    emit_event.reset_mock()
    end_backfill(first)

    assert redis.get(LOCK_KEY) == second_lock
    assert sorted(_runs(emit_event, *CLOSED)) == sorted((user, under_first[user], status) for user in (second, waiting))

    emit_event.reset_mock()
    _finish(second)

    assert not redis.exists(LOCK_KEY)
    assert _runs(emit_event, *CLOSED) == [(waiting, under_second[waiting], SyncStatus.SUCCESS)]


def test_completed_chain_closes_its_secondaries(
    profiles: list[UUID], emit_event: MagicMock, mocker: MockerFixture
) -> None:
    primary = profiles[0]
    opened = _start(emit_event, primary, "started")
    mocker.patch(f"{MODULE}.get_pending_types", autospec=True, return_value=[])
    mocker.patch(f"{MODULE}.advance_window", autospec=True, return_value=False)

    emit_event.reset_mock()
    assert trigger_next_pending_type(str(primary))["status"] == "complete"

    assert sorted(_runs(emit_event, *CLOSED)) == sorted((user, opened[user], SyncStatus.SUCCESS) for user in profiles)
    assert not get_redis_client().keys("linked_sync:*")


@pytest.mark.parametrize("end_backfill", [_stop_on_error, _finish], ids=["error", "success"])
def test_one_failed_notification_does_not_skip_the_others(
    profiles: list[UUID],
    emit_event: MagicMock,
    end_backfill: Callable[[UUID], None],
) -> None:
    primary, *secondaries = profiles
    _start(emit_event, primary, "started")

    emit_event.reset_mock()
    emit_event.side_effect = [ConnectionError("redis went away"), None]
    end_backfill(primary)

    assert {user for user, _, _ in _runs(emit_event, *CLOSED)} == set(secondaries)
    assert not get_redis_client().keys("linked_sync:*")


def test_backfill_restarted_during_release_can_still_release_its_own_lock(
    profiles: list[UUID], emit_event: MagicMock, mocker: MockerFixture
) -> None:
    """The same user may win the shared lock again the moment the finished backfill lets go of it."""
    primary = profiles[0]
    _start(emit_event, primary, "started")

    def release_then_restart(*args: Any, **kwargs: Any) -> tuple[str, str | None] | None:
        token = release_primary_for_user(*args, **kwargs)
        _start(emit_event, primary, "started")
        return token

    release = mocker.patch(f"{MODULE}.release_primary_for_user", autospec=True, side_effect=release_then_restart)
    _stop_on_error(primary)
    release.side_effect = release_primary_for_user
    assert get_redis_client().exists(LOCK_KEY)

    _stop_on_error(primary)

    assert not get_redis_client().exists(LOCK_KEY)


@pytest.mark.parametrize("end_backfill", [_stop_on_error, _finish], ids=["error", "success"])
def test_failed_read_keeps_the_secondary_runs(
    profiles: list[UUID],
    emit_event: MagicMock,
    mocker: MockerFixture,
    end_backfill: Callable[[UUID], None],
) -> None:
    primary, *secondaries = profiles
    opened = _start(emit_event, primary, "started")
    mocker.patch(f"{MODULE}.get_secondary_runs", autospec=True, side_effect=ConnectionError("redis went away"))

    end_backfill(primary)

    redis = get_redis_client()
    assert not redis.exists(LOCK_KEY)
    [runs_key] = redis.keys("linked_sync:*")
    assert redis.hgetall(runs_key) == {opened[user]: str(user) for user in secondaries}


@pytest.mark.parametrize(
    ("end_backfill", "expected_status", "expected_error"),
    [
        (_stop_on_error, SyncStatus.FAILED, ERROR_MSG),
        (_finish, SyncStatus.SUCCESS, None),
    ],
    ids=["error", "success"],
)
def test_failed_release_can_be_retried(
    profiles: list[UUID],
    emit_event: MagicMock,
    mocker: MockerFixture,
    end_backfill: Callable[[UUID], None],
    expected_status: SyncStatus,
    expected_error: str | None,
) -> None:
    """A Redis error during the release must leave everything the next cleanup needs, including terminal errors."""
    primary, *secondaries = profiles
    opened = _start(emit_event, primary, "started")
    redis = get_redis_client()
    mapping_key = _get_key(str(primary), "shared_provider_user_id")
    token_key = f"linked_sync:garmin:{PROVIDER_USER_ID}:backfill:token:{primary}"
    before = redis.mget(mapping_key, token_key, LOCK_KEY)
    assert all(before)

    run_script = redis.eval

    def fail_on_the_shared_lock(script: str, numkeys: int, *args: Any) -> Any:
        if LOCK_KEY in args:
            raise ConnectionError("redis went away")
        return run_script(script, numkeys, *args)

    outage = mocker.patch.object(redis, "eval", autospec=True, side_effect=fail_on_the_shared_lock)
    with pytest.raises(ConnectionError):
        end_backfill(primary)
    mocker.stop(outage)

    assert redis.mget(mapping_key, token_key, LOCK_KEY) == before

    mocker.patch(f"{MODULE}.get_pending_types", autospec=True, return_value=[])
    mocker.patch(f"{MODULE}.advance_window", autospec=True, return_value=False)
    emit_event.reset_mock()
    assert trigger_next_pending_type(str(primary))["status"] == "complete"

    closed_events = {
        call.kwargs["user_id"]: call.kwargs for call in emit_event.call_args_list if call.kwargs["status"] in CLOSED
    }
    for user in secondaries:
        assert closed_events[user]["run_id"] == opened[user]
        assert closed_events[user]["status"] == expected_status
        assert closed_events[user].get("error") == expected_error
    assert not redis.exists(mapping_key)
    assert not redis.keys("linked_sync:*")


def test_release_without_a_token_still_removes_the_mapping(profiles: list[UUID], emit_event: MagicMock) -> None:
    primary = profiles[0]
    _start(emit_event, primary, "started")
    redis = get_redis_client()
    redis.delete(f"linked_sync:garmin:{PROVIDER_USER_ID}:backfill:token:{primary}")
    lock = redis.get(LOCK_KEY)

    emit_event.reset_mock()
    _finish(primary)

    assert not redis.exists(_get_key(str(primary), "shared_provider_user_id"))
    assert redis.get(LOCK_KEY) == lock
    assert not _runs(emit_event, *CLOSED)
    assert release_primary_for_user("garmin", PROVIDER_USER_ID, primary, scope="backfill") is None


def test_primary_that_finishes_during_registration_is_replaced(
    profiles: list[UUID], emit_event: MagicMock, mocker: MockerFixture
) -> None:
    """Losing the lock to a primary that is gone a moment later must not leave a run nobody closes."""
    first, second, _ = profiles
    won = (True, "token", second)
    mocker.patch(f"{MODULE}.try_become_primary", autospec=True, side_effect=[(False, "", first), won])

    assert start_full_backfill(str(second))["status"] == "started"

    started_runs = _runs(emit_event, SyncStatus.IN_PROGRESS)
    cancelled_runs = {(u, rid) for u, rid, _ in _runs(emit_event, SyncStatus.CANCELLED)}
    second_started = [rid for u, rid, _ in started_runs if u == second]
    assert len(second_started) == 2
    assert second_started[0] != second_started[1]
    assert (second, second_started[0]) in cancelled_runs
    # Any proactive secondary whose registration returned False must also be cancelled.
    for u, rid, _ in started_runs:
        if u != second:
            assert (u, rid) in cancelled_runs


def test_secondary_started_is_emitted_before_registration(
    profiles: list[UUID], emit_event: MagicMock, mocker: MockerFixture
) -> None:
    """STARTED must be emitted before register_secondary at both proactive and self-join sites."""
    first, second, waiting = profiles
    observed_before_register: list[tuple[UUID, str]] = []

    def spy_register(
        provider: str,
        provider_user_id: str,
        user_id: UUID,
        *,
        run_id: str,
        scope: str = "pull",
        expected_primary: str | None = None,
    ) -> bool:
        started_so_far = {(u, rid) for u, rid, _ in _runs(emit_event, SyncStatus.IN_PROGRESS)}
        assert (user_id, run_id) in started_so_far
        observed_before_register.append((user_id, run_id))
        return register_secondary(
            provider,
            provider_user_id,
            user_id,
            run_id=run_id,
            scope=scope,
            expected_primary=expected_primary,
        )

    mocker.patch(f"{MODULE}.register_secondary", autospec=True, side_effect=spy_register)

    # Proactive registration site
    assert start_full_backfill(str(first))["status"] == "started"
    assert {u for u, _ in observed_before_register} == {second, waiting}

    # Self-join registration site
    observed_before_register.clear()
    emit_event.reset_mock()
    assert start_full_backfill(str(waiting))["status"] == "secondary"
    assert len(observed_before_register) == 1
    assert observed_before_register[0][0] == waiting


def test_failed_secondary_registration_closes_run(
    profiles: list[UUID], emit_event: MagicMock, mocker: MockerFixture
) -> None:
    """An exception during register_secondary must close the opened run at both sites."""
    first, second, waiting = profiles

    # Proactive site: registration raises, primary still starts, secondary run is cancelled
    mocker.patch(f"{MODULE}.register_secondary", autospec=True, side_effect=ConnectionError("redis went away"))
    assert start_full_backfill(str(first))["status"] == "started"
    proactive_started = [(u, rid) for u, rid, _ in _runs(emit_event, SyncStatus.IN_PROGRESS) if u != first]
    proactive_cancelled = {(u, rid) for u, rid, _ in _runs(emit_event, SyncStatus.CANCELLED)}
    assert len(proactive_started) == 1
    assert proactive_started[0] in proactive_cancelled

    # Self-join site: registration raises, opened secondary run is cancelled and error propagates
    emit_event.reset_mock()
    with pytest.raises(ConnectionError):
        start_full_backfill(str(waiting))
    self_started = [(u, rid) for u, rid, _ in _runs(emit_event, SyncStatus.IN_PROGRESS)]
    self_cancelled = {(u, rid) for u, rid, _ in _runs(emit_event, SyncStatus.CANCELLED)}
    assert len(self_started) == 1
    assert self_started[0][0] == waiting
    assert self_started[0] in self_cancelled


def test_register_secondary_needs_a_primary() -> None:
    assert not register_secondary("garmin", PROVIDER_USER_ID, uuid4(), run_id="run", scope="backfill")
    assert not get_redis_client().keys("linked_sync:*")


def test_store_primary_outcome_is_atomic_and_requires_token(
    profiles: list[UUID], emit_event: MagicMock, mocker: MockerFixture
) -> None:
    """store_primary_outcome must atomically require the token without a GET+SETEX race."""
    primary = profiles[0]
    redis = get_redis_client()
    assert not store_primary_outcome("garmin", PROVIDER_USER_ID, primary, '{"status": "failed"}', scope="backfill")
    assert not redis.keys("linked_sync:*:outcome:*")

    _start(emit_event, primary, "started")
    get_spy = mocker.spy(redis, "get")
    setex_spy = mocker.spy(redis, "setex")
    assert store_primary_outcome("garmin", PROVIDER_USER_ID, primary, '{"status": "failed"}', scope="backfill")
    assert get_spy.call_count == 0
    assert setex_spy.call_count == 0


def test_persisted_outcome_consumed_atomically_with_release(
    profiles: list[UUID], emit_event: MagicMock, mocker: MockerFixture
) -> None:
    """Consuming a persisted failure must happen inside the release Lua script, not a second Redis call."""
    primary, *secondaries = profiles
    opened = _start(emit_event, primary, "started")
    redis = get_redis_client()

    real_eval = redis.eval

    def fail_on_lock_eval(script: str, numkeys: int, *args: Any) -> Any:
        if LOCK_KEY in args:
            raise ConnectionError("redis went away")
        return real_eval(script, numkeys, *args)

    outage = mocker.patch.object(redis, "eval", autospec=True, side_effect=fail_on_lock_eval)
    with pytest.raises(ConnectionError):
        _stop_on_error(primary)
    mocker.stop(outage)

    # Allow only the single release Lua eval; any second eval (separate consume step) fails.
    eval_calls = 0

    def allow_only_single_eval(script: str, numkeys: int, *args: Any) -> Any:
        nonlocal eval_calls
        eval_calls += 1
        if eval_calls > 1:
            raise ConnectionError("second eval should not happen")
        return real_eval(script, numkeys, *args)

    mocker.patch.object(redis, "eval", autospec=True, side_effect=allow_only_single_eval)
    emit_event.reset_mock()
    _finish(primary)

    closed_events = {
        call.kwargs["user_id"]: call.kwargs for call in emit_event.call_args_list if call.kwargs["status"] in CLOSED
    }
    for user in secondaries:
        assert closed_events[user]["run_id"] == opened[user]
        assert closed_events[user]["status"] == SyncStatus.FAILED
        assert closed_events[user].get("error") == ERROR_MSG
    assert not redis.keys("linked_sync:*")


def test_malformed_persisted_outcome_fails_closed(profiles: list[UUID], emit_event: MagicMock) -> None:
    """A corrupted persisted outcome payload must report FAILED instead of falling back to SUCCESS."""
    primary, *secondaries = profiles
    opened = _start(emit_event, primary, "started")
    redis = get_redis_client()
    token = redis.get(f"linked_sync:garmin:{PROVIDER_USER_ID}:backfill:token:{primary}")
    assert isinstance(token, str)
    redis.setex(f"linked_sync:garmin:{PROVIDER_USER_ID}:backfill:outcome:{token}", 3600, "{not-valid-json")

    emit_event.reset_mock()
    _finish(primary)

    closed_events = {
        call.kwargs["user_id"]: call.kwargs for call in emit_event.call_args_list if call.kwargs["status"] in CLOSED
    }
    for user in secondaries:
        assert closed_events[user]["run_id"] == opened[user]
        assert closed_events[user]["status"] == SyncStatus.FAILED
        assert closed_events[user].get("error") == "Malformed persisted backfill outcome"


def test_ambiguous_register_error_after_commit_preserves_registration(
    profiles: list[UUID], emit_event: MagicMock, mocker: MockerFixture
) -> None:
    """If register_secondary committed before its reply was lost, neither site may emit CANCELLED."""
    first, second, waiting = profiles

    def commit_then_lose_reply(*args: Any, **kwargs: Any) -> bool:
        assert register_secondary(*args, **kwargs)
        raise ConnectionError("reply lost after Redis commit")

    # Proactive site
    mocker.patch(f"{MODULE}.register_secondary", autospec=True, side_effect=commit_then_lose_reply)
    assert start_full_backfill(str(first))["status"] == "started"
    assert not _runs(emit_event, SyncStatus.CANCELLED)

    # Self-join site
    emit_event.reset_mock()
    assert start_full_backfill(str(waiting))["status"] == "secondary"
    assert not _runs(emit_event, SyncStatus.CANCELLED)

    # Primary failure still reaches all committed secondaries cleanly.
    emit_event.reset_mock()
    _stop_on_error(first)
    failed_users = {user for user, _, status in _runs(emit_event, SyncStatus.FAILED)}
    assert failed_users == {second, waiting}


@pytest.mark.parametrize("outcome_mode", ["false_after_close", "error_after_close"])
def test_register_reconciliation_does_not_overwrite_terminal_failure_in_db(
    db: Session, mocker: MockerFixture, outcome_mode: str
) -> None:
    """If the primary already closed a committed secondary run, reconciliation must preserve FAILED."""
    for target in (f"{MODULE}.SessionLocal", "app.services.sync_status_service.SessionLocal"):
        session = mocker.patch(target, autospec=True)
        session.return_value.__enter__.return_value = db
        session.return_value.__exit__.return_value = None
    mocker.patch(f"{MODULE}.trigger_backfill_for_type", autospec=True)
    mocker.patch("app.services.sync_status_service._maybe_dispatch_outgoing_webhook", autospec=True)

    users = [UserFactory() for _ in range(2)]
    for user in users:
        UserConnectionFactory(user=user, provider="garmin", provider_user_id=PROVIDER_USER_ID, scope=None)
    first, second = [u.id for u in users]

    assert start_full_backfill(str(first))["status"] == "started"

    captured_run_ids: list[str] = []

    def commit_then_primary_fails(*args: Any, **kwargs: Any) -> bool:
        assert register_secondary(*args, **kwargs)
        captured_run_ids.append(kwargs["run_id"])
        _stop_on_error(first)
        if outcome_mode == "error_after_close":
            raise ConnectionError("reply lost after commit and primary close")
        return False

    mocker.patch(f"{MODULE}.register_secondary", autospec=True, side_effect=commit_then_primary_fails)
    assert start_full_backfill(str(second))["status"] == "secondary"
    assert len(captured_run_ids) == 1

    run = SyncRunRepository().get_by_run_key(db, captured_run_ids[0])
    assert run is not None
    assert run.status == SyncStatus.FAILED
    assert run.error == ERROR_MSG


def test_unreachable_redis_during_reconciliation_does_not_blindly_cancel(
    profiles: list[UUID], emit_event: MagicMock, mocker: MockerFixture
) -> None:
    """When Redis stays unreachable during reconciliation, do not blindly emit CANCELLED."""
    first, _, waiting = profiles
    assert start_full_backfill(str(first))["status"] == "started"

    redis = get_redis_client()
    real_eval = redis.eval

    def fail_registration_and_check(script: str, numkeys: int, *args: Any) -> Any:
        if any(":secondaries:" in str(a) for a in args):
            raise ConnectionError("redis unreachable")
        return real_eval(script, numkeys, *args)

    mocker.patch.object(redis, "eval", autospec=True, side_effect=fail_registration_and_check)
    emit_event.reset_mock()
    with pytest.raises(ConnectionError):
        start_full_backfill(str(waiting))
    assert not _runs(emit_event, SyncStatus.CANCELLED)
