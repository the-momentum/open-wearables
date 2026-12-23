"""Shared sync coordination for linked OW accounts.

When multiple OpenWearables profiles share the same external provider
account (e.g. one Garmin account linked to N testers), only one profile
should make the API call or accept the inbound webhook.  All others are
*secondaries*: they receive a fan-out of the already-parsed data and a
LINKED_ACCOUNT sync status event that points at the primary.

Redis keys (scoped to provider + provider_user_id + scope):

  linked_sync:{provider}:{provider_user_id}:{scope}:primary
      String "{user_id}:{token}".  SET NX — first caller wins.

  linked_sync:{provider}:{provider_user_id}:{scope}:secondaries:{token}
      Redis HASH of run_id -> user_id: the secondary runs waiting on the primary
      that holds *token*.  Keyed by token so that a primary whose lock lapsed can
      only ever close its own secondaries, never those of its replacement.

  linked_sync:{provider}:{provider_user_id}:{scope}:outcome:{token}
      Optional terminal outcome payload stored for *token* before release so a
      retry after a transient release failure still reports the original error.

*scope* separates concurrent sync types, e.g. "pull" vs "backfill".
"""

import threading
from typing import Literal, cast
from uuid import UUID, uuid4

from app.config import settings
from app.integrations.redis_client import get_redis_client
from app.utils.structured_logging import get_logger

logger = get_logger(__name__)

_PREFIX = "linked_sync"
# Garmin backfill holds its lock across tasks with no renewer; TTL bounds crashed runs.
_BACKFILL_TTL = 4 * 60 * 60
# The token and its secondaries outlive the lock, so a primary that finishes late can still close its own runs.
_LATE_RELEASE_TTL = 24 * 60 * 60

# Atomically delete a key only if its current value matches ARGV[1].
# Prevents releasing a lock that was already expired and re-acquired by
# another caller between our last GET and the DEL.
_RELEASE_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""

# Persist a terminal outcome bound to the user's currently stored primary token in one
# atomic script so a concurrent release cannot leave an orphaned outcome key behind.
_STORE_OUTCOME_LUA = """
local token = redis.call("get", KEYS[1])
if not token then
    return 0
end
redis.call("set", ARGV[1] .. token, ARGV[3], "EX", ARGV[2])
return 1
"""

# Release the lock with the stored token, consume any persisted outcome for that token,
# and return {token, outcome}. One script, so a Redis error leaves either every key or
# none, and the caller can retry without losing a stored failure. KEYS[3] is optional.
_RELEASE_FOR_USER_LUA = """
local token = redis.call("get", KEYS[2])
if KEYS[3] then
    redis.call("del", KEYS[3])
end
if not token then
    return nil
end
redis.call("del", KEYS[2])
if redis.call("get", KEYS[1]) == ARGV[1] .. ":" .. token then
    redis.call("del", KEYS[1])
end
local outcome_key = ARGV[2] .. token
local outcome = redis.call("get", outcome_key)
if outcome then
    redis.call("del", outcome_key)
end
return {token, outcome or false}
"""

# Extend a lease we still own; if it lapsed unclaimed (Redis was unreachable for longer than
# a lease), take it back. 0 means another holder has it now.
_RENEW_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("expire", KEYS[1], ARGV[2])
end
if redis.call("set", KEYS[1], ARGV[1], "NX", "EX", ARGV[2]) then
    return 1
end
return 0
"""

# Record a secondary run only while the primary it waits on still holds the lock. Once that
# primary has released, no run can be added behind the one read of its secondaries.
_REGISTER_LUA = """
if redis.call("get", KEYS[1]) ~= ARGV[1] then
    return 0
end
redis.call("hset", KEYS[2], ARGV[2], ARGV[3])
redis.call("expire", KEYS[2], ARGV[4])
return 1
"""

# Inspect whether run_id is registered with expected_primary:
#   "registered"   - run_id is in expected_primary's secondaries hash
#   "unregistered" - expected_primary still holds the lock and run_id is absent
#   "released"     - expected_primary no longer holds the lock (it may already have closed run_id)
_CHECK_REGISTRATION_LUA = """
if redis.call("hexists", KEYS[2], ARGV[2]) == 1 then
    return "registered"
end
if redis.call("get", KEYS[1]) == ARGV[1] then
    return "unregistered"
end
return "released"
"""

RegistrationState = Literal["registered", "unregistered", "released"]


def _primary_key(provider: str, provider_user_id: str, scope: str) -> str:
    return f"{_PREFIX}:{provider}:{provider_user_id}:{scope}:primary"


def _ttl_for(scope: str) -> int:
    """Pull renews its lease as it works; the backfill scope spans tasks and cannot."""
    return settings.linked_sync_pull_lease_seconds if scope == "pull" else _BACKFILL_TTL


def _secondaries_key(provider: str, provider_user_id: str, scope: str, token: str) -> str:
    return f"{_PREFIX}:{provider}:{provider_user_id}:{scope}:secondaries:{token}"


def _token_key(provider: str, provider_user_id: str, scope: str, user_id: UUID) -> str:
    return f"{_PREFIX}:{provider}:{provider_user_id}:{scope}:token:{user_id}"


def _outcome_prefix(provider: str, provider_user_id: str, scope: str) -> str:
    return f"{_PREFIX}:{provider}:{provider_user_id}:{scope}:outcome:"


def try_become_primary(
    provider: str,
    provider_user_id: str,
    user_id: UUID,
    *,
    scope: str = "pull",
) -> tuple[bool, str, UUID | None]:
    """Try to become the primary for a shared sync run.

    Returns ``(True, token, user_id)`` when the caller wins the lock.
    Returns ``(False, "", existing_primary_user_id)`` when another caller
    already holds it.  ``existing_primary_user_id`` is None when the key
    exists but cannot be parsed (treat as "lock held by unknown primary").

    The caller must keep the returned *token* and pass it to
    :func:`release_primary` when the sync run ends.
    """
    client = get_redis_client()
    key = _primary_key(provider, provider_user_id, scope)
    token = uuid4().hex
    value = f"{user_id}:{token}"

    acquired = bool(client.set(key, value, nx=True, ex=_ttl_for(scope)))
    if acquired:
        return True, token, user_id

    raw = client.get(key)
    if raw:
        raw_str = raw if isinstance(raw, str) else raw.decode()
        parts = raw_str.split(":", 1)
        try:
            return False, "", UUID(parts[0])
        except (ValueError, IndexError):
            pass
    return False, "", None


def release_primary(
    provider: str,
    provider_user_id: str,
    user_id: UUID,
    token: str,
    *,
    scope: str = "pull",
) -> bool:
    """Atomically release the primary lock if the token still matches.

    Returns True when the lock was deleted.
    """
    key = _primary_key(provider, provider_user_id, scope)
    value = f"{user_id}:{token}"
    return bool(get_redis_client().eval(_RELEASE_LUA, 1, key, value))


# The renewer thread for the lease this task thread holds, if any.
_renewer = threading.local()

# The renewer only ever waits on stop.set(), so a join this long means it is blocked
# in Redis; it is a daemon thread and dies with the worker either way.
_JOIN_TIMEOUT_SECONDS = 5.0


def _renew_interval() -> float:
    """Four renewals per lease: one can be missed without the lock lapsing."""
    return settings.linked_sync_pull_lease_seconds / 4


def renew_primary(
    provider: str,
    provider_user_id: str,
    user_id: UUID,
    token: str,
    *,
    scope: str = "pull",
) -> bool:
    """Extend (or retake, if it lapsed unclaimed) the lease. False means another holder has it."""
    key = _primary_key(provider, provider_user_id, scope)
    value = f"{user_id}:{token}"
    return bool(get_redis_client().eval(_RENEW_LUA, 1, key, value, _ttl_for(scope)))


def bind_primary_lease(
    provider: str,
    provider_user_id: str | None,
    user_id: UUID,
    token: str,
    *,
    scope: str = "pull",
) -> None:
    """Hold a won lock alive from a daemon thread for as long as this run lasts.

    The thread dies with the worker process, so a killed or restarted worker stops
    renewing and the lock frees itself within one lease. A no-op without a token, so
    callers that are not primary need no branch.
    """
    clear_primary_lease()
    if not token or not provider_user_id:
        return
    stop = threading.Event()

    def renew_until_stopped() -> None:
        while not stop.wait(_renew_interval()):
            try:
                held = renew_primary(provider, provider_user_id, user_id, token, scope=scope)
            except Exception as exc:
                # An unreachable Redis means nobody else can take the lock either, so keep holding.
                logger.warning(
                    "Could not renew lease",
                    provider=provider,
                    action="lease_renew_error",
                    scope=scope,
                    user_id=str(user_id),
                    error=str(exc),
                )
                continue
            if not held:
                # release_primary is token-guarded, so the run's own release stays a safe no-op.
                logger.warning(
                    "Lost lease mid-sync — another profile now holds it",
                    provider=provider,
                    action="lease_lost",
                    scope=scope,
                    user_id=str(user_id),
                )
                return

    thread = threading.Thread(target=renew_until_stopped, name=f"lease-renew-{provider}-{scope}", daemon=True)
    _renewer.state = (stop, thread)
    thread.start()


def clear_primary_lease() -> None:
    """Stop renewing. Safe to call when nothing is bound, and safe to call twice.

    Call it before release_primary: a renewal racing the release would retake the lock.
    """
    state: tuple[threading.Event, threading.Thread] | None = getattr(_renewer, "state", None)
    _renewer.state = None
    if state is None:
        return
    stop, thread = state
    stop.set()
    thread.join(timeout=_JOIN_TIMEOUT_SECONDS)


def store_primary_token(
    provider: str,
    provider_user_id: str,
    user_id: UUID,
    token: str,
    *,
    scope: str = "pull",
) -> None:
    """Persist the primary lock token so a different task can release it later.

    Necessary for long-running operations (e.g. Garmin backfill) that span
    multiple Celery tasks: the task that acquired the lock stores the token
    here; the completion task reads and deletes it via
    :func:`release_primary_for_user`.
    """
    get_redis_client().setex(_token_key(provider, provider_user_id, scope, user_id), _LATE_RELEASE_TTL, token)


def store_primary_outcome(
    provider: str,
    provider_user_id: str,
    user_id: UUID,
    outcome: str,
    *,
    scope: str = "pull",
) -> bool:
    """Atomically persist a terminal outcome bound to the user's currently stored primary token.

    Returns True when a token existed and the outcome was recorded.
    """
    return bool(
        get_redis_client().eval(
            _STORE_OUTCOME_LUA,
            1,
            _token_key(provider, provider_user_id, scope, user_id),
            _outcome_prefix(provider, provider_user_id, scope),
            _LATE_RELEASE_TTL,
            outcome,
        )
    )


def release_primary_for_user(
    provider: str,
    provider_user_id: str,
    user_id: UUID,
    *,
    scope: str = "pull",
    cleanup_key: str | None = None,
) -> tuple[str, str | None] | None:
    """Release the primary lock using the persisted token and consume any stored outcome.

    Atomically reads and deletes the token stored by :func:`store_primary_token`,
    releases the primary lock if that token still holds it, and reads and deletes any
    persisted outcome for that token. *cleanup_key* is deleted in the same step, also
    when no token was stored.
    Returns ``(token, outcome)``, or None when no token was stored.
    """
    keys = [
        _primary_key(provider, provider_user_id, scope),
        _token_key(provider, provider_user_id, scope, user_id),
    ]
    if cleanup_key is not None:
        keys.append(cleanup_key)
    raw = cast(
        list[str | bytes | None] | None,
        get_redis_client().eval(
            _RELEASE_FOR_USER_LUA,
            len(keys),
            *keys,
            str(user_id),
            _outcome_prefix(provider, provider_user_id, scope),
        ),
    )
    if not raw:
        return None
    raw_token, raw_outcome = raw
    if raw_token is None:
        return None
    token = raw_token if isinstance(raw_token, str) else raw_token.decode()
    outcome: str | None = None
    if raw_outcome is not None:
        outcome = raw_outcome if isinstance(raw_outcome, str) else raw_outcome.decode()
    return token, outcome


def get_primary_lock_value(
    provider: str,
    provider_user_id: str,
    *,
    scope: str = "pull",
) -> str | None:
    """Return the current primary lock value ``{user_id}:{token}``, or None if unlocked."""
    raw = get_redis_client().get(_primary_key(provider, provider_user_id, scope))
    if not raw:
        return None
    return raw if isinstance(raw, str) else raw.decode()


def register_secondary(
    provider: str,
    provider_user_id: str,
    user_id: UUID,
    *,
    run_id: str,
    scope: str = "pull",
    expected_primary: str | None = None,
) -> bool:
    """Register *run_id* of *user_id* with the primary that holds the lock right now.

    When *expected_primary* (``{primary_user_id}:{token}``) is provided, registration
    succeeds only if that exact primary still holds the lock.
    Returns False when no primary holds it (or it changed hands meanwhile), so nobody
    would close the run: the caller should try to become primary again.
    """
    client = get_redis_client()
    primary_key = _primary_key(provider, provider_user_id, scope)
    if expected_primary is None:
        raw = client.get(primary_key)
        if not raw:
            return False
        primary = raw if isinstance(raw, str) else raw.decode()
    else:
        if not expected_primary:
            return False
        primary = expected_primary
    token = primary.rpartition(":")[2]
    if not token:
        return False
    return bool(
        client.eval(
            _REGISTER_LUA,
            2,
            primary_key,
            _secondaries_key(provider, provider_user_id, scope, token),
            primary,
            run_id,
            str(user_id),
            _LATE_RELEASE_TTL,
        )
    )


def check_secondary_registration(
    provider: str,
    provider_user_id: str,
    expected_primary: str,
    run_id: str,
    *,
    scope: str = "pull",
) -> RegistrationState:
    """Check whether *run_id* is registered under *expected_primary*.

    Used after an ambiguous or failed :func:`register_secondary` call to avoid
    cancelling a run that the primary already owns or has already closed.
    """
    token = expected_primary.rpartition(":")[2]
    if not token:
        return "released"
    raw = cast(
        str | bytes,
        get_redis_client().eval(
            _CHECK_REGISTRATION_LUA,
            2,
            _primary_key(provider, provider_user_id, scope),
            _secondaries_key(provider, provider_user_id, scope, token),
            expected_primary,
            run_id,
        ),
    )
    state = raw if isinstance(raw, str) else raw.decode()
    return cast(RegistrationState, state)


def get_secondary_runs(
    provider: str,
    provider_user_id: str,
    token: str,
    *,
    scope: str = "pull",
) -> dict[str, UUID]:
    """Return the ``run_id -> user_id`` pairs registered with the primary that owns *token*."""
    members = cast(
        dict[str, str], get_redis_client().hgetall(_secondaries_key(provider, provider_user_id, scope, token))
    )
    return {run_id: UUID(user_id) for run_id, user_id in members.items()}


def clear_secondaries(
    provider: str,
    provider_user_id: str,
    token: str,
    *,
    scope: str = "pull",
) -> None:
    """Delete the runs registered with the primary that owns *token*, after fan-out is complete."""
    get_redis_client().delete(_secondaries_key(provider, provider_user_id, scope, token))


def release_stale_primary(
    provider: str,
    provider_user_id: str,
    *,
    scope: str = "pull",
) -> bool:
    """Unconditionally delete the primary lock.

    Use ONLY when the lock holder is confirmed gone (e.g. user deleted, connection
    revoked) so the lock would never be released naturally before TTL expiry.
    Returns True when the key was deleted.
    """
    return bool(get_redis_client().delete(_primary_key(provider, provider_user_id, scope)))
