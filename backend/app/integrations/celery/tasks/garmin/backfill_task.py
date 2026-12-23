"""Celery tasks for Garmin backfill orchestration.

Contains the entry-point task (``start_full_backfill``) and the chaining task
(``trigger_next_pending_type``) that advances through data types and windows.

Per-type trigger logic lives in ``backfill_trigger``.
Timeout detection lives in ``backfill_timeout``.
Redis state management lives in ``app.services.providers.garmin.backfill_state``.
"""

import contextlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import UUID

from celery import shared_task

from app.constants.celery_tasks import CeleryTask
from app.database import SessionLocal
from app.integrations.celery.tasks.garmin.backfill_trigger import trigger_backfill_for_type
from app.integrations.redis_client import get_redis_client
from app.repositories.sync_run_repository import SyncRunRepository
from app.repositories.user_connection_repository import UserConnectionRepository
from app.schemas.sync_status import SyncScope, SyncSource, SyncStatus
from app.services.providers.garmin.backfill_config import (
    BACKFILL_DATA_TYPES,
    BACKFILL_WINDOW_COUNT,
    DELAY_BETWEEN_TYPES,
    MAX_BACKFILL_DAYS,
    REDIS_TTL,
)
from app.services.providers.garmin.backfill_state import (
    _get_key,
    acquire_backfill_lock,
    advance_window,
    clear_retry_state,
    complete_backfill,
    enter_retry_phase,
    get_current_window,
    get_next_retry_target,
    get_pending_types,
    get_retry_targets,
    get_total_windows,
    get_trace_id,
    init_window_state,
    is_retry_phase,
    mark_type_failed,
    release_backfill_lock,
    reset_type_status,
    set_trace_id,
    setup_retry_window,
    update_window_cell,
)
from app.services.providers.garmin.oauth import is_garmin_permission_scope
from app.services.sync_coordination import (
    check_secondary_registration,
    clear_secondaries,
    get_primary_lock_value,
    get_secondary_runs,
    register_secondary,
    release_primary_for_user,
    store_primary_outcome,
    store_primary_token,
    try_become_primary,
)
from app.services.sync_status_service import (
    _run_key,
    emit_sync_cancelled,
    emit_sync_completed,
    emit_sync_failed,
    emit_sync_progress,
    emit_sync_started,
    last_backfill_requested_until,
)
from app.utils.structured_logging import get_logger

logger = get_logger(__name__)


def _release_shared_backfill_primary(
    user_id: str,
    *,
    overall_status: SyncStatus = SyncStatus.SUCCESS,
    error: str | None = None,
) -> None:
    """Release the shared primary lock, then close the secondary runs registered with it.

    Everything here is bound to the lock token this user won. If the lock lapsed and another
    profile took over, its lock and its secondaries are left alone.
    """
    mapping_key = _get_key(user_id, "shared_provider_user_id")
    raw = get_redis_client().get(mapping_key)
    if not raw:
        return
    provider_user_id = raw if isinstance(raw, str) else raw.decode()

    # Persist non-success outcomes under the current lock token before releasing so that if
    # the release fails transiently and a later completion path retries with SUCCESS, secondaries
    # still receive the original terminal failure and error message.
    if error is not None or overall_status != SyncStatus.SUCCESS:
        persisted_status = SyncStatus.FAILED if error is not None else overall_status
        store_primary_outcome(
            "garmin",
            provider_user_id,
            UUID(user_id),
            json.dumps({"status": persisted_status.value, "error": error}),
            scope="backfill",
        )

    # The mapping goes together with the lock. Deleted earlier, a failed release could not be retried;
    # deleted later, it could be the new value of this user's next backfill.
    # Release before the read: nobody can register with this token afterwards, so the read is complete.
    released = release_primary_for_user(
        "garmin", provider_user_id, UUID(user_id), scope="backfill", cleanup_key=mapping_key
    )
    if not released:
        return
    token, raw_outcome = released

    if error is None and overall_status == SyncStatus.SUCCESS and raw_outcome:
        try:
            persisted = json.loads(raw_outcome)
            if not isinstance(persisted, dict):
                raise TypeError("Persisted backfill outcome must be a JSON object")
            persisted_status = SyncStatus(persisted["status"])
            persisted_error = persisted.get("error")
            if persisted_error is not None and not isinstance(persisted_error, str):
                raise TypeError("Persisted backfill outcome error must be a string or null")
            overall_status = persisted_status
            error = persisted_error
        except (ValueError, KeyError, TypeError) as exc:
            logger.error(
                "Malformed persisted backfill outcome",
                provider="garmin",
                user_id=user_id,
                exc_info=exc,
            )
            overall_status = SyncStatus.FAILED
            error = "Malformed persisted backfill outcome"

    if _close_secondary_runs(user_id, provider_user_id, token, overall_status=overall_status, error=error):
        clear_secondaries("garmin", provider_user_id, token, scope="backfill")


def _close_secondary_runs(
    primary_user_id: str,
    provider_user_id: str,
    token: str,
    *,
    overall_status: SyncStatus,
    error: str | None,
) -> bool:
    """Emit the closing event to every run registered under *token*. Never raises.

    Returns False when the runs could not be read, so none of them was notified.
    """
    try:
        secondary_runs = get_secondary_runs("garmin", provider_user_id, token, scope="backfill")
    except Exception as exc:
        logger.error(
            "Failed to read backfill secondaries",
            provider="garmin",
            user_id=primary_user_id,
            exc_info=exc,
        )
        return False

    for run_id, secondary_id in secondary_runs.items():
        try:
            if error is None:
                emit_sync_completed(
                    secondary_id,
                    "garmin",
                    SyncSource.LINKED_ACCOUNT,
                    run_id=run_id,
                    scope=SyncScope.HISTORICAL,
                    status=overall_status,
                    message="Garmin backfill complete (data synced via linked profile)",
                    primary_user_id=UUID(primary_user_id),
                )
            else:
                emit_sync_failed(
                    secondary_id,
                    "garmin",
                    SyncSource.LINKED_ACCOUNT,
                    run_id=run_id,
                    scope=SyncScope.HISTORICAL,
                    error=error,
                    message="Garmin backfill failed (via linked profile)",
                    primary_user_id=UUID(primary_user_id),
                )
        except Exception as exc:
            logger.error(
                "Failed to notify backfill secondary",
                provider="garmin",
                user_id=primary_user_id,
                secondary_user_id=str(secondary_id),
                run_id=run_id,
                exc_info=exc,
            )
    return True


def _cancel_unregistered_secondary_run(
    user_id: UUID,
    *,
    run_id: str,
    primary_user_id: UUID | None,
    trace_id: str,
) -> None:
    """Close a secondary run whose registration did not succeed so it never stays IN_PROGRESS."""
    try:
        emit_sync_cancelled(
            user_id,
            "garmin",
            SyncSource.LINKED_ACCOUNT,
            run_id=run_id,
            scope=SyncScope.HISTORICAL,
            message="Linked Garmin backfill ended before registration",
            metadata={
                "trace_id": trace_id,
                "primary_user_id": str(primary_user_id) if primary_user_id else None,
            },
        )
    except Exception as exc:
        logger.error(
            "Failed to cancel unregistered backfill secondary run",
            provider="garmin",
            user_id=str(user_id),
            run_id=run_id,
            exc_info=exc,
        )


def _is_secondary_run_closed(run_id: str) -> bool | None:
    """Return True if *run_id* already has a terminal status in Redis or Postgres.

    Returns False only when both stores were checked without error and neither
    recorded a terminal status; returns None when an error prevents ruling out closure.
    """
    indeterminate = False
    try:
        raw = get_redis_client().get(_run_key(run_id))
        if raw:
            payload = json.loads(raw if isinstance(raw, str) else raw.decode())
            if isinstance(payload, dict) and (
                payload.get("ended_at") is not None
                or (payload.get("status") is not None and payload.get("status") != SyncStatus.IN_PROGRESS.value)
            ):
                return True
    except Exception as exc:
        logger.error(
            "Failed to inspect secondary run status in Redis",
            provider="garmin",
            run_id=run_id,
            exc_info=exc,
        )
        indeterminate = True

    try:
        with SessionLocal() as db:
            run = SyncRunRepository().get_by_run_key(db, run_id)
            if run is not None and (run.ended_at is not None or run.status != SyncStatus.IN_PROGRESS):
                return True
    except Exception as exc:
        logger.error(
            "Failed to inspect secondary run status in Postgres",
            provider="garmin",
            run_id=run_id,
            exc_info=exc,
        )
        indeterminate = True

    return None if indeterminate else False


def _reconcile_secondary_registration(
    provider_user_id: str,
    user_id: UUID,
    *,
    run_id: str,
    primary_user_id: UUID | None,
    expected_primary: str,
    trace_id: str,
) -> Literal["registered", "closed", "cancelled", "unknown"]:
    """Verify whether *run_id* was registered or already closed before emitting CANCELLED."""
    if not expected_primary:
        _cancel_unregistered_secondary_run(
            user_id,
            run_id=run_id,
            primary_user_id=primary_user_id,
            trace_id=trace_id,
        )
        return "cancelled"

    try:
        state = check_secondary_registration("garmin", provider_user_id, expected_primary, run_id, scope="backfill")
    except Exception as exc:
        logger.error(
            "Failed to verify secondary registration state; skipping cancellation",
            provider="garmin",
            user_id=str(user_id),
            run_id=run_id,
            exc_info=exc,
        )
        return "unknown"

    if state == "registered":
        return "registered"

    if state == "released":
        closed = _is_secondary_run_closed(run_id)
        if closed is True:
            return "closed"
        if closed is None:
            return "unknown"

    _cancel_unregistered_secondary_run(
        user_id,
        run_id=run_id,
        primary_user_id=primary_user_id,
        trace_id=trace_id,
    )
    return "cancelled"


def _join_shared_backfill(
    provider_user_id: str,
    user_id: UUID,
    trace_id: str,
) -> tuple[str | None, UUID | None]:
    """Win the shared backfill lock, or open and register a secondary run with the primary that holds it.

    Emits STARTED before registering so a primary releasing immediately after registration
    cannot have its terminal event overwritten by a later STARTED. Any unconfirmed registration
    is reconciled against Redis/Postgres before cancelling so an already-registered or closed
    run never has its terminal status overwritten by CANCELLED.

    Returns ``(token, None)`` as primary and ``(None, primary_user_id)`` as secondary.
    """
    attempt = 0
    while True:
        won, token, primary_user_id = try_become_primary("garmin", provider_user_id, user_id, scope="backfill")
        if won:
            return token, None
        expected_primary = get_primary_lock_value("garmin", provider_user_id, scope="backfill") or ""
        if expected_primary:
            with contextlib.suppress(ValueError):
                primary_user_id = UUID(expected_primary.split(":", 1)[0])
        attempt += 1
        # Distinct run_id per attempt (<= 64 chars to fit SyncRun.run_key) so a cancelled
        # attempt never collides with a retry or a promoted primary run (SyncRun.ended_at is sticky).
        sec_run_id = f"garmin_backfill_{user_id}_{trace_id[:4]}_l{attempt}"
        emit_sync_started(
            user_id,
            "garmin",
            SyncSource.LINKED_ACCOUNT,
            run_id=sec_run_id,
            scope=SyncScope.HISTORICAL,
            message="Garmin backfill running via linked OW profile",
            primary_user_id=primary_user_id,
            metadata={
                "trace_id": trace_id,
                "primary_user_id": str(primary_user_id) if primary_user_id else None,
            },
        )
        try:
            registered = register_secondary(
                "garmin",
                provider_user_id,
                user_id,
                run_id=sec_run_id,
                scope="backfill",
                expected_primary=expected_primary,
            )
        except Exception:
            outcome = _reconcile_secondary_registration(
                provider_user_id,
                user_id,
                run_id=sec_run_id,
                primary_user_id=primary_user_id,
                expected_primary=expected_primary,
                trace_id=trace_id,
            )
            if outcome in ("registered", "closed"):
                return None, primary_user_id
            raise
        if registered:
            return None, primary_user_id
        outcome = _reconcile_secondary_registration(
            provider_user_id,
            user_id,
            run_id=sec_run_id,
            primary_user_id=primary_user_id,
            expected_primary=expected_primary,
            trace_id=trace_id,
        )
        if outcome in ("registered", "closed"):
            return None, primary_user_id
        # The primary finished between the two calls, so the lock is up for grabs again.


@shared_task(name=CeleryTask.GARMIN_START_FULL_BACKFILL)
def start_full_backfill(user_id: str, since: str | None = None) -> dict[str, Any]:
    """Initialize and start full 30-day backfill for all backfill data types.

    This is called after OAuth connection to auto-trigger historical sync.
    Triggers the first type and the rest will chain via webhooks.
    If existing state is detected (resume after crash), resumes from current window.
    On a reconnect, ``since`` (ISO) limits the backfill to the gap since the last sync.
    """

    try:
        UUID(user_id)
    except ValueError as e:
        logger.error(
            "Invalid user_id",
            user_id=user_id,
            error=str(e),
        )
        return {"error": f"Invalid user_id: {e}"}

    # Skip backfill only when we *know* the user hasn't granted HISTORICAL_DATA_EXPORT.
    # scope=None (or a stale OAuth token scope stored before permissions stopped falling
    # back to token_response.scope) means the permissions fetch failed during OAuth
    # (best-effort) and the userPermissionsChange webhook hasn't updated it yet — treat
    # that as unknown and proceed so the user doesn't get silently blocked.
    with SessionLocal() as db:
        connection_repo = UserConnectionRepository()
        connection = connection_repo.get_by_user_and_provider(db, UUID(user_id), "garmin")
        if not connection:
            logger.info(
                "Skipping backfill -- no Garmin connection found",
                provider="garmin",
                user_id=user_id,
            )
            return {"status": "skipped", "reason": "No Garmin connection found"}
        if (
            connection.scope is not None
            and is_garmin_permission_scope(connection.scope)
            and "HISTORICAL_DATA_EXPORT" not in connection.scope.split()
        ):
            logger.info(
                "Skipping backfill -- HISTORICAL_DATA_EXPORT not granted",
                provider="garmin",
                user_id=user_id,
                scope=connection.scope,
            )
            return {"status": "skipped", "reason": "HISTORICAL_DATA_EXPORT permission not granted"}

        # Garmin rejects a range it was already asked for with a 409 and sends nothing, so a reconnect
        # requests only the gap, starting after the last accepted backfill window (+1s for second truncation).
        start = None
        if since is not None:
            start = datetime.fromisoformat(since)
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            requested_until = last_backfill_requested_until(db, UUID(user_id), "garmin")
            if requested_until is not None:
                start = max(start, requested_until + timedelta(seconds=1))
            if start >= datetime.now(timezone.utc):
                return {"status": "skipped", "reason": "No gap since the last backfill"}

    # Acquire exclusive lock
    if not acquire_backfill_lock(user_id):
        logger.warning(
            "Backfill already in progress",
            provider="garmin",
            user_id=user_id,
        )
        return {"error": "Backfill already in progress", "status": "rejected"}

    trace_id = set_trace_id(user_id)

    # If this Garmin account is shared across multiple OW profiles, only one
    # profile should make the API calls.  Others register as secondaries and
    # receive data via webhook fan-out (activities.py / wellness.py).
    if connection.provider_user_id:
        try:
            shared_token, existing_primary = _join_shared_backfill(connection.provider_user_id, UUID(user_id), trace_id)
        except Exception:
            release_backfill_lock(user_id)
            raise
        if shared_token is None:
            release_backfill_lock(user_id)
            logger.info(
                "Backfill secondary: another profile already running backfill for this Garmin account",
                provider="garmin",
                trace_id=trace_id,
                user_id=user_id,
                primary_user_id=str(existing_primary) if existing_primary else None,
            )
            return {"status": "secondary", "primary_user_id": str(existing_primary) if existing_primary else None}

        # Won the shared lock — store token and provider_user_id for cross-task release
        store_primary_token("garmin", connection.provider_user_id, UUID(user_id), shared_token, scope="backfill")
        get_redis_client().setex(_get_key(user_id, "shared_provider_user_id"), REDIS_TTL, connection.provider_user_id)

        # Proactively emit emit_sync_started(LINKED_ACCOUNT) for every other OW profile sharing this
        # Garmin account so they show sync activity without needing to trigger manually.
        # Only notify profiles that haven't already self-registered (they'll have a trace_id
        # from their own start_full_backfill call in that case).
        # Wrapped in try/except so a failure here never aborts the primary backfill.
        try:
            with SessionLocal() as db:
                other_connections = UserConnectionRepository().get_all_by_provider_user_id(
                    db, "garmin", connection.provider_user_id
                )
            for conn in other_connections:
                if conn.user_id == UUID(user_id):
                    continue
                existing_trace = get_trace_id(str(conn.user_id))
                if existing_trace:
                    # Secondary already self-registered; skip to avoid creating a stale run.
                    continue
                sec_trace_id = set_trace_id(str(conn.user_id))
                sec_run_id = f"garmin_backfill_{conn.user_id}_{sec_trace_id}"
                emit_sync_started(
                    conn.user_id,
                    "garmin",
                    SyncSource.LINKED_ACCOUNT,
                    run_id=sec_run_id,
                    scope=SyncScope.HISTORICAL,
                    message="Garmin backfill in progress via linked OW profile",
                    primary_user_id=UUID(user_id),
                    metadata={
                        "trace_id": sec_trace_id,
                        "primary_user_id": user_id,
                    },
                )
                expected_primary = f"{user_id}:{shared_token}"
                try:
                    registered = register_secondary(
                        "garmin",
                        connection.provider_user_id,
                        conn.user_id,
                        run_id=sec_run_id,
                        scope="backfill",
                        expected_primary=expected_primary,
                    )
                except Exception:
                    outcome = _reconcile_secondary_registration(
                        connection.provider_user_id,
                        conn.user_id,
                        run_id=sec_run_id,
                        primary_user_id=UUID(user_id),
                        expected_primary=expected_primary,
                        trace_id=sec_trace_id,
                    )
                    if outcome == "closed":
                        break
                    if outcome != "registered":
                        raise
                else:
                    if not registered:
                        outcome = _reconcile_secondary_registration(
                            connection.provider_user_id,
                            conn.user_id,
                            run_id=sec_run_id,
                            primary_user_id=UUID(user_id),
                            expected_primary=expected_primary,
                            trace_id=sec_trace_id,
                        )
                        if outcome != "registered":
                            break  # Lock already gone: run was either closed or cancelled
                logger.info(
                    "Notified linked profile of backfill start",
                    provider="garmin",
                    trace_id=trace_id,
                    user_id=user_id,
                    secondary_user_id=str(conn.user_id),
                )
        except Exception as exc:
            logger.error(
                "Failed to notify linked profiles of backfill start; continuing",
                provider="garmin",
                user_id=user_id,
                error=str(exc),
            )

    # Check for existing state (resume detection)
    current_window = get_current_window(user_id)

    if current_window > 0:
        pending = get_pending_types(user_id)

        logger.info(
            "Resuming backfill from persisted state",
            provider="garmin",
            trace_id=trace_id,
            user_id=user_id,
            window=current_window,
            pending_types=pending,
        )

        emit_sync_started(
            UUID(user_id),
            "garmin",
            SyncSource.BACKFILL,
            run_id=f"garmin_backfill_{user_id}_{trace_id}",
            scope=SyncScope.HISTORICAL,
            message=f"Resuming Garmin backfill at window {current_window}",
            metadata={
                "trace_id": trace_id,
                "current_window": current_window,
                "total_windows": get_total_windows(user_id),
                "pending_types": pending,
            },
        )

        if pending:
            trigger_backfill_for_type.apply_async(args=[user_id, pending[0]], countdown=1)
        else:
            trigger_next_pending_type.apply_async(args=[user_id], countdown=1)

        return {
            "status": "resumed",
            "user_id": user_id,
            "trace_id": trace_id,
            "window": current_window,
        }

    # Fresh start
    init_window_state(user_id, total_windows=BACKFILL_WINDOW_COUNT, start=start)

    logger.info(
        "Starting full backfill",
        provider="garmin",
        trace_id=trace_id,
        user_id=user_id,
        total_types=len(BACKFILL_DATA_TYPES),
        total_windows=BACKFILL_WINDOW_COUNT,
        target_days=MAX_BACKFILL_DAYS,
    )

    emit_sync_started(
        UUID(user_id),
        "garmin",
        SyncSource.BACKFILL,
        run_id=f"garmin_backfill_{user_id}_{trace_id}",
        scope=SyncScope.HISTORICAL,
        message=f"Starting Garmin {MAX_BACKFILL_DAYS}-day historical backfill",
        metadata={
            "trace_id": trace_id,
            "total_types": len(BACKFILL_DATA_TYPES),
            "total_windows": BACKFILL_WINDOW_COUNT,
            "target_days": MAX_BACKFILL_DAYS,
        },
    )

    for data_type in BACKFILL_DATA_TYPES:
        reset_type_status(user_id, data_type)

    first_type = BACKFILL_DATA_TYPES[0]
    trigger_backfill_for_type.apply_async(args=[user_id, first_type], countdown=1)

    return {
        "status": "started",
        "user_id": user_id,
        "trace_id": trace_id,
        "total_types": len(BACKFILL_DATA_TYPES),
        "total_windows": BACKFILL_WINDOW_COUNT,
        "target_days": MAX_BACKFILL_DAYS,
        "first_type": first_type,
    }


@shared_task(name=CeleryTask.GARMIN_TRIGGER_NEXT_PENDING_TYPE)
def trigger_next_pending_type(user_id: str) -> dict[str, Any]:
    """Trigger the next pending data type in the backfill sequence.

    Called after a webhook receives data for a type, or after a type fails.
    """

    trace_id = get_trace_id(user_id)

    pending_types = get_pending_types(user_id)

    if not pending_types:
        if is_retry_phase(user_id):
            retry_window_str = get_redis_client().get(_get_key(user_id, "retry_current_window"))
            retry_type_str = get_redis_client().get(_get_key(user_id, "retry_current_type"))
            if retry_window_str and retry_type_str:
                current_status = get_redis_client().get(_get_key(user_id, "types", retry_type_str, "status"))  # ty:ignore[invalid-argument-type]
                if current_status == "success":
                    update_window_cell(user_id, int(retry_window_str), retry_type_str, "done")  # ty:ignore[invalid-argument-type]
                elif current_status == "timed_out":
                    update_window_cell(user_id, int(retry_window_str), retry_type_str, "failed")  # ty:ignore[invalid-argument-type]
                    mark_type_failed(user_id, retry_type_str, "Timed out during retry (escalated to failed)")  # ty:ignore[invalid-argument-type]
                elif current_status == "failed":
                    update_window_cell(user_id, int(retry_window_str), retry_type_str, "failed")  # ty:ignore[invalid-argument-type]

            next_entry = get_next_retry_target(user_id)
            if next_entry:
                setup_retry_window(user_id, next_entry["window"])
                get_redis_client().setex(_get_key(user_id, "retry_current_type"), REDIS_TTL, next_entry["type"])
                reset_type_status(user_id, next_entry["type"])
                trigger_backfill_for_type.apply_async(
                    args=[user_id, next_entry["type"]],
                    countdown=DELAY_BETWEEN_TYPES,
                )
                logger.info(
                    "Retry phase: triggering next type",
                    provider="garmin",
                    trace_id=trace_id,
                    user_id=user_id,
                    retry_type=next_entry["type"],
                    retry_window=next_entry["window"],
                )
                return {"status": "retry_phase", "retrying": next_entry}

            clear_retry_state(user_id)
            complete_backfill(user_id)
            _run_id = f"garmin_backfill_{user_id}_{trace_id}" if trace_id else f"garmin_backfill_{user_id}"
            _release_shared_backfill_primary(user_id, overall_status=SyncStatus.SUCCESS)
            logger.info(
                "Retry phase complete, backfill finalized",
                provider="garmin",
                trace_id=trace_id,
                user_id=user_id,
            )
            emit_sync_completed(
                UUID(user_id),
                "garmin",
                SyncSource.BACKFILL,
                run_id=_run_id,
                scope=SyncScope.HISTORICAL,
                status=SyncStatus.SUCCESS,
                message="Garmin backfill complete (retry phase finalized)",
                metadata={"trace_id": trace_id, "via": "retry_phase"},
            )
            return {"status": "complete"}

        has_more = advance_window(user_id)
        if has_more:
            current_window = get_current_window(user_id)
            logger.info(
                "Window complete, advancing to next",
                provider="garmin",
                trace_id=trace_id,
                user_id=user_id,
                window=current_window,
                total_windows=get_total_windows(user_id),
            )
            total_windows = get_total_windows(user_id)
            _run_id = f"garmin_backfill_{user_id}_{trace_id}" if trace_id else f"garmin_backfill_{user_id}"
            emit_sync_progress(
                UUID(user_id),
                "garmin",
                SyncSource.BACKFILL,
                run_id=_run_id,
                message=f"Garmin backfill: window {current_window + 1}/{total_windows}",
                progress_value=(current_window / total_windows) if total_windows else None,
                items_processed=current_window,
                items_total=total_windows,
                metadata={"trace_id": trace_id, "window": current_window, "total_windows": total_windows},
            )
            first_type = BACKFILL_DATA_TYPES[0]
            trigger_backfill_for_type.apply_async(args=[user_id, first_type], countdown=DELAY_BETWEEN_TYPES)
            return {"status": "advancing_window", "window": current_window}

        retry_entries = get_retry_targets(user_id)
        if retry_entries and not is_retry_phase(user_id):
            enter_retry_phase(user_id, retry_entries)
            first_entry = get_next_retry_target(user_id)
            if first_entry:
                setup_retry_window(user_id, first_entry["window"])
                get_redis_client().setex(
                    _get_key(user_id, "retry_current_type"),
                    REDIS_TTL,
                    first_entry["type"],
                )
                reset_type_status(user_id, first_entry["type"])
                trigger_backfill_for_type.apply_async(
                    args=[user_id, first_entry["type"]],
                    countdown=DELAY_BETWEEN_TYPES,
                )
                logger.info(
                    "Retry phase: triggering first type",
                    provider="garmin",
                    trace_id=trace_id,
                    user_id=user_id,
                    retry_type=first_entry["type"],
                    retry_window=first_entry["window"],
                )
                return {"status": "retry_phase", "retrying": first_entry}

        clear_retry_state(user_id)
        complete_backfill(user_id)
        _run_id = f"garmin_backfill_{user_id}_{trace_id}" if trace_id else f"garmin_backfill_{user_id}"
        _release_shared_backfill_primary(user_id, overall_status=SyncStatus.SUCCESS)
        completed_windows = get_current_window(user_id)
        logger.info(
            "Backfill complete",
            provider="garmin",
            trace_id=trace_id,
            user_id=user_id,
            completed_windows=completed_windows,
        )
        emit_sync_completed(
            UUID(user_id),
            "garmin",
            SyncSource.BACKFILL,
            run_id=_run_id,
            scope=SyncScope.HISTORICAL,
            status=SyncStatus.SUCCESS,
            message="Garmin backfill complete",
            items_processed=completed_windows,
            metadata={"trace_id": trace_id, "completed_windows": completed_windows},
        )
        return {"status": "complete", "completed_windows": completed_windows}

    next_type = pending_types[0]
    logger.info(
        "Triggering next backfill type",
        provider="garmin",
        trace_id=trace_id,
        user_id=user_id,
        next_type=next_type,
        remaining=len(pending_types),
    )

    trigger_backfill_for_type.apply_async(args=[user_id, next_type], countdown=DELAY_BETWEEN_TYPES)

    return {"status": "continuing", "next_type": next_type, "pending_count": len(pending_types)}


# Aliases for backwards compatibility
trigger_next_backfill = trigger_next_pending_type
continue_garmin_backfill = trigger_next_pending_type
