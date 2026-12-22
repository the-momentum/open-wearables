"""Sync status service.

Centralised emission, persistence, and distribution of sync status events.

Architecture:
- Producers (Celery tasks, webhook handlers) call ``emit()`` to publish a
  :class:`SyncStatusEvent`.
- Events are appended to a capped per-user Redis list (``recent``) and a
  per-run hash so that consumers can replay history when the SSE stream
  starts and inspect the state of any individual run.
- Events are also published on Redis pub/sub channels so any FastAPI
  worker can fan them out to connected SSE clients in real time.

Channels:
- ``sync:status:user:<user_id>``  — all events for a single user
- ``sync:status:all``             — every event (used by admin/dashboard
  consumers)

Keys (all TTL'd to ``HISTORY_TTL_SECONDS``):
- ``sync:status:user:<user_id>:recent``     — list of JSON events (LPUSH)
- ``sync:status:user:<user_id>:runs_by_time`` — run_ids scored by event time (ZADD)
- ``sync:status:runs_by_time``              — the same across all users, capped at ``MAX_INDEXED_RUNS``
- ``sync:status:run:<run_id>``              — JSON-encoded latest event
- ``sync:status:run:<run_id>:started_at``   — ISO start time, since later events drop it
"""

import logging
import threading
import time
from collections.abc import Callable, Generator, Iterable
from contextlib import suppress
from datetime import datetime, timezone
from typing import Any, Protocol, cast
from uuid import UUID, uuid4

from app.config import settings
from app.constants.series_types.sdk.reproductive_health import SDK_TYPE_TO_REPRODUCTIVE_HEALTH_TYPE
from app.constants.series_types.sdk.sync_types import sdk_types_for
from app.database import DbSession, SessionLocal
from app.extensions import events as extension_events
from app.integrations import rollup_queue
from app.integrations.redis_client import get_redis_client
from app.models import SyncRun
from app.repositories.data_type_coverage_repository import data_type_coverage_repository
from app.repositories.sync_run_repository import HistoricalTypeRow, sync_run_repository
from app.schemas.enums import EventCategory
from app.schemas.providers.mobile_sdk import CoveredRange, SDKDataTypeSyncState, SDKSyncState
from app.schemas.sync_status import (
    DataTypeKind,
    DataTypeOutcome,
    SyncRunDetail,
    SyncRunRecord,
    SyncRunSummary,
    SyncRunWrite,
    SyncScope,
    SyncSource,
    SyncStage,
    SyncStatus,
    SyncStatusEvent,
)
from app.services.outgoing_webhooks import events as outgoing
from app.utils.context import trace_id_var
from app.utils.sse import format_comment, format_event
from app.utils.structured_logging import get_logger

logger = get_logger(__name__)

HISTORY_TTL_SECONDS = 24 * 60 * 60  # 24h
MAX_RECENT_EVENTS = 200
SSE_HEARTBEAT_SECONDS = 15.0
SSE_POLL_TIMEOUT_SECONDS = 1.0


def _user_channel(user_id: str | UUID) -> str:
    return f"sync:status:user:{user_id}"


def _global_channel() -> str:
    return "sync:status:all"


def _user_recent_key(user_id: str | UUID) -> str:
    return f"sync:status:user:{user_id}:recent"


# Run ids scored by the time of their latest event: trimmed on write and read newest-first,
# so the index follows the retention window rather than the user's lifetime activity. The key
# name differs from the plain set it replaces, so old set-typed keys expire unread.
_USER_RUNS_KEY_TEMPLATE = "sync:status:user:{user_id}:runs_by_time"

# Same index across all users, so the admin view reads one key instead of scanning for users.
_ALL_RUNS_KEY = "sync:status:runs_by_time"
MAX_INDEXED_RUNS = 10_000

# Run ids fetched per round trip while walking an index for a filtered page.
_RUN_READ_CHUNK = 200


def _user_runs_key(user_id: str | UUID) -> str:
    return _USER_RUNS_KEY_TEMPLATE.format(user_id=user_id)


def _run_key(run_id: str) -> str:
    return f"sync:status:run:{run_id}"


def _run_started_key(run_id: str) -> str:
    return f"sync:status:run:{run_id}:started_at"


def new_run_id(prefix: str = "run") -> str:
    """Allocate a fresh run identifier."""
    return f"{prefix}_{uuid4().hex[:16]}"


_PERSISTED_STAGES = frozenset(
    {SyncStage.STARTED, SyncStage.COMPLETED, SyncStage.FAILED, SyncStage.CANCELLED},
)

# A type we know went wrong, as opposed to one that simply ended with nothing to write.
# STALE and UNFINISHED mean we lost track of it, which is a failure from the consumer's
# side too: the history they were promised is not there.
_FAILED_DATA_TYPE_STATUSES = frozenset(
    {SyncStatus.FAILED, SyncStatus.STALE, SyncStatus.UNFINISHED, SyncStatus.CANCELLED},
)

# Metadata keys that are only the transport for a column, so they are not stored twice.
_META_COLUMN_KEYS = frozenset({"inserted", "updated"})


def is_persisted_scope(scope: SyncScope | str) -> bool:
    """Whether runs of this scope are stored at all.

    Historical runs always are. Live ones need persist_live_sync_runs as well, since a live
    run is one row per webhook and per SDK batch.
    """
    if not settings.sync_run_tracking_enabled:
        return False
    return SyncScope(scope) == SyncScope.HISTORICAL or settings.persist_live_sync_runs


class _HasStatus(Protocol):
    @property
    def status(self) -> SyncStatus: ...


def run_status_from(outcomes: Iterable[_HasStatus]) -> SyncStatus:
    """Overall status of a run, from the outcomes of its data types."""
    match {outcome.status for outcome in outcomes}:
        case seen if seen == {SyncStatus.SKIPPED}:
            return SyncStatus.SKIPPED
        case seen if seen <= {SyncStatus.SUCCESS, SyncStatus.SKIPPED}:
            return SyncStatus.SUCCESS
        case seen if seen <= {SyncStatus.FAILED, SyncStatus.SKIPPED}:
            return SyncStatus.FAILED
        case _:
            return SyncStatus.PARTIAL


def try_persist_run(event: SyncStatusEvent) -> None:
    """Store the event's run in Postgres, best effort.

    Only the opening and closing events are stored. Progress carries nothing durable and
    would overwrite the run's meta with its own, so it stays in Redis, where the stale
    sweep reads it back as a liveness signal.

    Uses its own session so it never joins the caller's transaction, and swallows
    failures: a sync must not fail because run tracking did.
    """
    if SyncStage(event.stage) not in _PERSISTED_STAGES or not is_persisted_scope(event.scope):
        return

    try:
        with SessionLocal() as db:
            sync_run_repository.upsert_run(
                db,
                SyncRunWrite(
                    run_key=event.run_id,
                    user_id=event.user_id,
                    provider=event.provider,
                    source=SyncSource(event.source),
                    scope=SyncScope(event.scope),
                    status=SyncStatus(event.status),
                    trace_id=trace_id_var.get(),
                    window_start=event.window_start,
                    window_end=event.window_end,
                    started_at=event.started_at or event.timestamp,
                    ended_at=event.ended_at,
                    items_inserted=event.metadata.get("inserted") or 0,
                    items_updated=event.metadata.get("updated") or 0,
                    error=event.error,
                    meta={k: v for k, v in event.metadata.items() if k not in _META_COLUMN_KEYS} or None,
                    updated_at=event.timestamp,
                ),
            )
    except Exception as exc:
        logger.warning(
            "Failed to persist sync run",
            provider=event.provider,
            action="sync_run_persist_failed",
            run_id=event.run_id,
            user_id=str(event.user_id),
            error=str(exc),
        )


def try_record_data_types(run_key: str, outcomes: list[DataTypeOutcome], *, scope: SyncScope | str) -> None:
    """Store the per-data-type outcomes of a run, best effort.

    Takes the scope so a run we never stored is skipped without a lookup.
    """
    if not outcomes or not is_persisted_scope(scope):
        return

    outcomes = _one_per_data_type(outcomes)
    try:
        with SessionLocal() as db:
            run = sync_run_repository.get_by_run_key(db, run_key)
            if run is None:
                return
            sync_run_repository.upsert_data_types(
                db,
                run_id=run.id,
                outcomes=outcomes,
                updated_at=datetime.now(timezone.utc),
            )
            _dispatch_data_type_webhooks(db, run, outcomes)
    except Exception as exc:
        logger.warning(
            "Failed to record sync run data types",
            action="sync_run_data_types_failed",
            run_id=run_key,
            error=str(exc),
        )


def _one_per_data_type(outcomes: list[DataTypeOutcome]) -> list[DataTypeOutcome]:
    """Merge outcomes reporting the same data type, as two fetch tasks writing one series type do.

    Stored one after another, the later verdict would replace the earlier one: a task that
    wrote nothing would turn a type another task filled into SKIPPED.
    """
    by_type: dict[str, list[DataTypeOutcome]] = {}
    for outcome in outcomes:
        by_type.setdefault(outcome.data_type, []).append(outcome)
    return [group[0] if len(group) == 1 else _merged(group) for group in by_type.values()]


def _merged(group: list[DataTypeOutcome]) -> DataTypeOutcome:
    verdicts = [o for o in group if o.status != SyncStatus.IN_PROGRESS]
    reported = [o.reported_records for o in group if o.reported_records is not None]
    starts = [o.covered_start for o in group if o.covered_start is not None]
    ends = [o.covered_end for o in group if o.covered_end is not None]
    return group[0].model_copy(
        update={
            "status": run_status_from(verdicts) if verdicts else SyncStatus.IN_PROGRESS,
            "reported_records": sum(reported) if reported else None,
            "items_inserted": sum(o.items_inserted for o in group),
            "items_updated": sum(o.items_updated for o in group),
            "covered_start": min(starts, default=None),
            "covered_end": max(ends, default=None),
            "error_code": next((o.error_code for o in group if o.error_code), None),
            "error": next((o.error for o in group if o.error), None),
        }
    )


def _dispatch_data_type_webhooks(db: DbSession, run: SyncRun, outcomes: list[DataTypeOutcome]) -> None:
    """Forward the data types that reached a verdict, as stored for the run.

    IN_PROGRESS outcomes are skipped: an SDK export reports its types once per batch long
    before they are done, and only the log's end event knows how each one turned out.
    The stored row is sent rather than the outcome, so the counts and span cover every
    batch the type reported, not only the last one.

    Fires per type rather than per run, so a consumer learns a type's history is in
    without waiting for the whole backfill. The idempotency key is the run and type, so a
    type reporting the same verdict twice is delivered once.
    """
    finished = [o.data_type for o in outcomes if o.status != SyncStatus.IN_PROGRESS]
    if not finished:
        return

    rows = sync_run_repository.get_data_types(db, run.id, finished)
    coverage = {
        (held.data_type, held.kind): held
        for held in data_type_coverage_repository.list_for_user(
            db, run.user_id, provider=run.provider, data_types=finished
        )
    }

    for row in rows:
        held = coverage.get((row.data_type, row.kind))
        outgoing.on_sync_data_type_finished(
            user_id=run.user_id,
            provider=run.provider,
            source=str(run.source),
            scope=str(run.scope),
            run_id=run.run_key,
            data_type=row.data_type,
            kind=row.kind,
            status=str(row.status),
            succeeded=row.status not in _FAILED_DATA_TYPE_STATUSES,
            native_data_type=row.native_type,
            reported_records=row.reported_records,
            items_inserted=row.items_inserted,
            items_updated=row.items_updated,
            covered_start=_iso(row.covered_start),
            covered_end=_iso(row.covered_end),
            coverage_start=_iso(held.coverage_start) if held else None,
            coverage_end=_iso(held.coverage_end) if held else None,
            error_code=row.error_code,
            error=row.error,
        )


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def list_stored_runs(
    db: DbSession,
    user_id: UUID,
    *,
    limit: int = 20,
    scope: SyncScope | None = None,
    since: datetime | None = None,
    provider: str | None = None,
    covered_from: datetime | None = None,
    covered_to: datetime | None = None,
) -> list[SyncRunRecord]:
    """Stored runs for a user, newest first.

    Reads Postgres rather than the Redis buffer, so it is not capped at 24h.
    """
    runs = sync_run_repository.list_for_user(
        db,
        user_id,
        limit=limit,
        scope=scope,
        since=since,
        provider=provider,
        covered_from=covered_from,
        covered_to=covered_to,
    )
    return [SyncRunRecord.model_validate(run) for run in runs]


def record_requested_window(run_key: str, window_start: datetime, window_end: datetime) -> None:
    """Store the window a provider accepted a backfill request for, best effort like try_persist_run."""
    if not settings.sync_run_tracking_enabled:
        return
    try:
        with SessionLocal() as db:
            sync_run_repository.record_window(db, run_key, window_start, window_end)
    except Exception as exc:
        logger.warning(
            "Failed to record requested window", action="sync_run_window_failed", run_id=run_key, error=str(exc)
        )


def last_backfill_requested_until(db: DbSession, user_id: UUID, provider: str) -> datetime | None:
    """End of the latest window the provider accepted a backfill request for."""
    return sync_run_repository.last_window_end(db, user_id, provider, SyncSource.BACKFILL)


# One SDK export names sleep and workouts differently per writer (batch vs the device's end event),
# and reports each reproductive health type on its own.
_SDK_EVENT_TYPE_NAMES: dict[str, str] = {
    "sleep": EventCategory.SLEEP,
    "SLEEP": EventCategory.SLEEP,
    "HKCategoryTypeIdentifierSleepAnalysis": EventCategory.SLEEP,
    "workout": EventCategory.WORKOUT,
    "workouts": EventCategory.WORKOUT,
    "WORKOUT": EventCategory.WORKOUT,
    "HKWorkoutTypeIdentifier": EventCategory.WORKOUT,
    **dict.fromkeys(SDK_TYPE_TO_REPRODUCTIVE_HEALTH_TYPE, EventCategory.REPRODUCTIVE_HEALTH),
}
# Exported as several device types, so done only when each of them is, and the whole run:
# a device type not exported yet has nothing on record.
_SDK_SPLIT_TYPES = frozenset({EventCategory.REPRODUCTIVE_HEALTH})

_FINISHED_STATUSES = frozenset({SyncStatus.SUCCESS, SyncStatus.SKIPPED})
# IN_PROGRESS is no verdict: a batch writes it while the end event is still to come.
_UNFINISHED_STATUSES = frozenset({SyncStatus.FAILED, SyncStatus.UNFINISHED, SyncStatus.STALE, SyncStatus.CANCELLED})


def _finished_types_by_run(rows: list[HistoricalTypeRow]) -> dict[UUID, dict[str, bool]]:
    """Per historical run, whether each type it reported finished; a run with no types yet maps to {}.

    A type exported as several device types finishes once each of them has: one still in
    flight must not hide behind another's verdict.
    """
    # Per run and type, the statuses of each device type. Only split types keep theirs apart:
    # sleep and workouts are one device type each, reported under two names.
    statuses: dict[UUID, dict[str, dict[str, set[SyncStatus]]]] = {}
    for row in rows:
        by_type = statuses.setdefault(row.run_id, {})
        if row.data_type is None or row.status is None:
            continue
        name = _SDK_EVENT_TYPE_NAMES.get(row.data_type, row.data_type)
        part = row.data_type if name in _SDK_SPLIT_TYPES else name
        by_type.setdefault(name, {}).setdefault(part, set()).add(SyncStatus(row.status))
    finished: dict[UUID, dict[str, bool]] = {}
    for run_id, by_type in statuses.items():
        verdicts = {name: all(map(_finished, parts.values())) for name, parts in by_type.items()}
        run_done = all(verdicts.values())
        for name in _SDK_SPLIT_TYPES & verdicts.keys():
            verdicts[name] = verdicts[name] and run_done
        finished[run_id] = verdicts
    return finished


def _finished(seen: set[SyncStatus]) -> bool:
    return bool(seen & _FINISHED_STATUSES) and not seen & _UNFINISHED_STATUSES


def _exported_ranges(rows: list[HistoricalTypeRow]) -> dict[str, CoveredRange]:
    """Per type, the span the latest historical export that reported one has sent so far.

    A type exported as several device types starts where the least advanced of them got to.
    """
    latest: dict[str, tuple[datetime, CoveredRange]] = {}
    for row in rows:
        if row.data_type is None or row.covered_start is None or row.covered_end is None:
            continue
        name = _SDK_EVENT_TYPE_NAMES.get(row.data_type, row.data_type)
        span = CoveredRange(startDate=row.covered_start, endDate=row.covered_end)
        held = latest.get(name)
        if held is not None and row.run_started_at == held[0]:
            span = CoveredRange(
                startDate=max(held[1].startDate, span.startDate), endDate=max(held[1].endDate, span.endDate)
            )
        elif held is not None and row.run_started_at < held[0]:
            continue
        latest[name] = (row.run_started_at, span)
    return {name: span for name, (_, span) in latest.items()}


def get_sdk_sync_state(db: DbSession, user_id: UUID, provider: str) -> SDKSyncState:
    """Where a user's SDK sync for this provider stands, from the runs and data we hold."""
    rows = sync_run_repository.historical_data_type_statuses(db, user_id, provider, SyncSource.SDK)
    finished_by_run = _finished_types_by_run(rows)
    exported = _exported_ranges(rows)
    # None, not False, without an export to judge by: SDKs without syncSessionId never record one.
    export_completed: bool | None = (
        any(types and all(types.values()) for types in finished_by_run.values()) if finished_by_run else None
    )
    type_finished: dict[str, bool] = {}
    for types in finished_by_run.values():
        for name, done in types.items():
            type_finished[name] = type_finished.get(name, False) or done

    def type_completed(data_type: str) -> bool | None:
        # A finished export covers types the device skipped for having no records.
        return True if export_completed else type_finished.get(data_type)

    held = data_type_coverage_repository.list_for_user(db, user_id, provider=provider)
    return SDKSyncState(
        provider=provider,
        historicalSyncCompleted=export_completed,
        syncedUntil=max((row.coverage_end for row in held), default=None),
        dataTypes=[
            SDKDataTypeSyncState(
                type=row.data_type,
                kind=DataTypeKind(row.kind),
                sdkTypes=sdk_types_for(provider, row.data_type),
                historicalSyncCompleted=type_completed(row.data_type),
                lastSyncedAt=row.last_written_at,
                coveredRange=CoveredRange(startDate=row.coverage_start, endDate=row.coverage_end),
                exportedRange=exported.get(row.data_type),
            )
            for row in held
        ],
    )


def get_stored_run(db: DbSession, run_key: str) -> SyncRunDetail | None:
    """One stored run with its per-data-type breakdown, or None when unknown."""
    run = sync_run_repository.get_with_data_types(db, run_key)
    return SyncRunDetail.model_validate(run) if run is not None else None


def _brings_new_data(event: SyncStatusEvent) -> bool:
    return event.stage == SyncStage.COMPLETED and event.status in (SyncStatus.SUCCESS, SyncStatus.PARTIAL)


def emit(event: SyncStatusEvent) -> None:
    """Persist and broadcast a sync status event.

    Failures are logged but never raised — sync flow must not be blocked
    by Redis problems.
    """
    # Mirror the SSE event into the structured logs so sync outcome metadata
    # (status, item counts, inserted/updated split, message) is queryable in the
    # deployment logs, not only on the frontend stream.
    match event.status:
        case SyncStatus.FAILED:
            level = logging.ERROR
        case SyncStatus.PARTIAL:
            level = logging.WARNING
        case _:
            level = logging.INFO
    extra: dict[str, Any] = {
        key: value
        for key, value in {
            "items_processed": event.items_processed,
            "items_total": event.items_total,
            "inserted": event.metadata.get("inserted"),
            "updated": event.metadata.get("updated"),
            "types": event.metadata.get("types"),
            "detail": event.message,
            "error": event.error,
        }.items()
        if value is not None
    }
    logger.log(
        level,
        "Sync status",
        provider=event.provider,
        action="sync_status",
        status=str(event.status),
        source=str(event.source),
        scope=str(event.scope),
        stage=str(event.stage),
        run_id=event.run_id,
        user_id=str(event.user_id),
        **extra,
    )

    try_persist_run(event)

    try:
        client = get_redis_client()
        payload = event.model_dump_json()
        user_id = str(event.user_id)

        scored_at = event.timestamp.timestamp()

        pipe = client.pipeline(transaction=False)
        pipe.lpush(_user_recent_key(user_id), payload)
        pipe.ltrim(_user_recent_key(user_id), 0, MAX_RECENT_EVENTS - 1)
        pipe.expire(_user_recent_key(user_id), HISTORY_TTL_SECONDS)
        pipe.zadd(_user_runs_key(user_id), {event.run_id: scored_at})
        pipe.zremrangebyscore(_user_runs_key(user_id), "-inf", scored_at - HISTORY_TTL_SECONDS)
        pipe.expire(_user_runs_key(user_id), HISTORY_TTL_SECONDS)
        pipe.zadd(_ALL_RUNS_KEY, {event.run_id: scored_at})
        pipe.zremrangebyscore(_ALL_RUNS_KEY, "-inf", scored_at - HISTORY_TTL_SECONDS)
        pipe.zremrangebyrank(_ALL_RUNS_KEY, 0, -(MAX_INDEXED_RUNS + 1))
        pipe.expire(_ALL_RUNS_KEY, HISTORY_TTL_SECONDS)
        pipe.set(_run_key(event.run_id), payload, ex=HISTORY_TTL_SECONDS)
        if event.stage == SyncStage.STARTED and event.started_at is not None:
            pipe.set(_run_started_key(event.run_id), event.started_at.isoformat(), ex=HISTORY_TTL_SECONDS, nx=True)
        if _brings_new_data(event) and extension_events.subscribed(extension_events.SYNC_COMPLETED):
            extension_events.record(pipe, extension_events.SYNC_COMPLETED, user_id)
        pipe.publish(_user_channel(user_id), payload)
        pipe.publish(_global_channel(), payload)
        pipe.execute()
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning(
            "Failed to emit sync status event",
            provider=event.provider,
            run_id=event.run_id,
            user_id=str(event.user_id),
            exc_info=exc,
        )

    # Dispatch outgoing webhooks in a background thread so the Svix HTTP
    # round-trip (~2 s) does not block the Celery task or inflate sync duration.
    threading.Thread(
        target=_maybe_dispatch_outgoing_webhook,
        args=(event,),
        daemon=True,
    ).start()


def _maybe_dispatch_outgoing_webhook(event: SyncStatusEvent) -> None:
    """Forward terminal sync events as outgoing webhooks (Svix).

    We only forward terminal transitions (started / completed / failed) to
    avoid spamming subscribers with intermediate progress updates.
    """
    try:
        stage = event.stage if isinstance(event.stage, str) else event.stage.value
        status = event.status if isinstance(event.status, str) else event.status.value
        source = event.source if isinstance(event.source, str) else event.source.value

        if stage == "started":
            outgoing.on_sync_started(
                user_id=event.user_id,
                provider=event.provider,
                source=source,
                run_id=event.run_id,
                message=event.message,
                metadata=event.metadata,
            )
        elif stage == "completed":
            outgoing.on_sync_completed(
                user_id=event.user_id,
                provider=event.provider,
                source=source,
                run_id=event.run_id,
                status=status,
                message=event.message,
                items_processed=event.items_processed,
                metadata=event.metadata,
                window_start=_iso(event.window_start),
                window_end=_iso(event.window_end),
            )
        elif stage == "failed":
            outgoing.on_sync_failed(
                user_id=event.user_id,
                provider=event.provider,
                source=source,
                run_id=event.run_id,
                error=event.error or "unknown",
                message=event.message,
                metadata=event.metadata,
            )
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug(
            "Failed to dispatch outgoing sync webhook",
            provider=event.provider,
            run_id=event.run_id,
            user_id=str(event.user_id),
            exc_info=exc,
        )


def emit_event(
    *,
    user_id: str | UUID,
    provider: str,
    source: SyncSource | str,
    stage: SyncStage | str,
    status: SyncStatus | str,
    scope: SyncScope | str = SyncScope.LIVE,
    run_id: str | None = None,
    message: str | None = None,
    progress: float | None = None,
    items_processed: int | None = None,
    items_total: int | None = None,
    error: str | None = None,
    primary_user_id: UUID | None = None,
    metadata: dict[str, Any] | None = None,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
    started_at: datetime | None = None,
    ended_at: datetime | None = None,
) -> SyncStatusEvent:
    """Convenience helper that builds and emits a :class:`SyncStatusEvent`."""
    event = SyncStatusEvent(
        run_id=run_id or new_run_id(),
        user_id=user_id if isinstance(user_id, UUID) else UUID(str(user_id)),
        provider=provider,
        source=SyncSource(source) if not isinstance(source, SyncSource) else source,
        scope=SyncScope(scope) if not isinstance(scope, SyncScope) else scope,
        stage=SyncStage(stage) if not isinstance(stage, SyncStage) else stage,
        status=SyncStatus(status) if not isinstance(status, SyncStatus) else status,
        message=message,
        progress=progress,
        items_processed=items_processed,
        items_total=items_total,
        error=error,
        primary_user_id=primary_user_id,
        metadata=metadata or {},
        window_start=window_start,
        window_end=window_end,
        started_at=started_at,
        ended_at=ended_at,
    )
    emit(event)
    return event


def last_event_at(run_ids: list[str]) -> dict[str, datetime] | None:
    """When each run last emitted anything, according to Redis.

    Runs missing from the result either never emitted or fell out of the 24h window.
    Returns None when Redis could not be read, which is not the same as nothing being
    alive: the caller must skip the sweep rather than close every candidate.
    """
    if not run_ids:
        return {}

    try:
        client = get_redis_client()
        pipe = client.pipeline(transaction=False)
        for run_id in run_ids:
            pipe.get(_run_key(run_id))

        seen: dict[str, datetime] = {}
        for run_id, raw in zip(run_ids, pipe.execute()):
            if not raw:
                continue
            with suppress(ValueError, TypeError):
                seen[run_id] = SyncStatusEvent.model_validate_json(raw).timestamp
        return seen
    except Exception as exc:
        logger.warning(
            "Failed to read sync run liveness",
            action="sync_run_liveness_failed",
            error=str(exc),
        )
        return None


def get_recent_events(user_id: str | UUID, limit: int = 50) -> list[SyncStatusEvent]:
    """Return the most recent stored events for a user (newest first)."""
    raw = get_redis_client().lrange(_user_recent_key(user_id), 0, max(0, limit - 1))
    events: list[SyncStatusEvent] = []
    for item in raw:
        with suppress(ValueError, TypeError):
            events.append(SyncStatusEvent.model_validate_json(item))
    return events


def get_run_summaries(user_id: str | UUID, limit: int = 20) -> list[SyncRunSummary]:
    """Aggregate recent events into per-run summaries (newest first).

    Reads the newest ``limit`` run ids from the per-user runs index, then fetches the latest
    event of each from its own key. Cost follows the page asked for rather than everything
    the user has ever synced, and it is not capped by the recent-events list.
    """
    return _read_run_summaries(_user_runs_key(user_id), limit)


def get_all_run_summaries(
    limit: int = 50,
    user_id_filter: str | UUID | None = None,
    provider_filter: str | None = None,
    status_filter: str | None = None,
    source_filter: str | None = None,
) -> list[SyncRunSummary]:
    """Run summaries across all users, newest first (for admin view).

    Walks the global runs index, or the user's own one when filtered by user, until
    ``limit`` runs pass the filters. Cost follows the page and the filters' selectivity,
    not the number of users; the global index holds at most ``MAX_INDEXED_RUNS``.
    """
    index_key = _user_runs_key(user_id_filter) if user_id_filter else _ALL_RUNS_KEY
    if not (provider_filter or status_filter or source_filter):
        return _read_run_summaries(index_key, limit)

    def matches(event: SyncStatusEvent) -> bool:
        return (
            (not provider_filter or event.provider == provider_filter)
            and (not status_filter or str(event.status) == status_filter)
            and (not source_filter or str(event.source) == source_filter)
        )

    return _read_run_summaries(index_key, limit, matches)


def _read_run_summaries(
    index_key: str,
    limit: int,
    matches: Callable[[SyncStatusEvent], bool] | None = None,
) -> list[SyncRunSummary]:
    """Latest event of the newest ``limit`` runs in an index that pass ``matches``."""
    client = get_redis_client()
    chunk = limit if matches is None else max(limit, _RUN_READ_CHUNK)

    events: list[SyncStatusEvent] = []
    offset = 0
    while len(events) < limit:
        run_ids = cast(list[str], client.zrevrange(index_key, offset, offset + chunk - 1))
        if not run_ids:
            break
        offset += len(run_ids)

        for item in cast(list[str | None], client.mget([_run_key(rid) for rid in run_ids])):
            if not item:
                continue
            with suppress(ValueError, TypeError):
                event = SyncStatusEvent.model_validate_json(item)
                if matches is None or matches(event):
                    events.append(event)

        if len(run_ids) < chunk:
            break

    events = events[:limit]
    started_at_by_run = _started_at_by_run([e.run_id for e in events if e.started_at is None])

    summaries = [
        SyncRunSummary(
            run_id=event.run_id,
            user_id=event.user_id,
            provider=event.provider,
            source=str(event.source),
            stage=str(event.stage),
            status=str(event.status),
            message=event.message,
            progress=event.progress,
            items_processed=event.items_processed,
            items_total=event.items_total,
            error=event.error,
            started_at=event.started_at or started_at_by_run.get(event.run_id),
            ended_at=event.ended_at,
            primary_user_id=event.primary_user_id,
            last_update=event.timestamp,
        )
        for event in events
    ]
    summaries.sort(key=lambda s: s.last_update, reverse=True)
    return summaries


def _started_at_by_run(run_ids: list[str]) -> dict[str, datetime]:
    """When each run started, for later events that no longer carry it."""
    if not run_ids:
        return {}
    values = cast(list[str | None], get_redis_client().mget([_run_started_key(rid) for rid in run_ids]))
    return {rid: datetime.fromisoformat(value) for rid, value in zip(run_ids, values) if value}


def stream_user_events(
    user_id: str | UUID,
    *,
    replay_last: int = 20,
    stop_event: threading.Event | None = None,
) -> Generator[str, None, None]:
    """Yield SSE-formatted strings for a user's status events.

    Subscribes to the per-user pub/sub channel **before** the replay so
    no events are dropped between the historical fetch and the live
    subscription. A heartbeat comment is sent every
    ``SSE_HEARTBEAT_SECONDS`` seconds so proxies don't close idle
    connections.
    """
    pubsub = get_redis_client().pubsub(ignore_subscribe_messages=True)
    pubsub.subscribe(_user_channel(user_id))
    # Drain the SUBSCRIBE acknowledgement so the subscription is fully
    # registered with Redis before we yield control to the consumer. Without
    # this, a publish that occurs immediately after the consumer connects
    # could race the subscribe and be missed.
    with suppress(Exception):
        pubsub.get_message(ignore_subscribe_messages=False, timeout=1.0)

    yield format_comment("connected")

    if replay_last > 0:
        for event in reversed(get_recent_events(user_id, limit=replay_last)):
            yield format_event(event.model_dump_json(), event_type="sync.status")

    last_heartbeat = time.monotonic()
    try:
        while stop_event is None or not stop_event.is_set():
            message = pubsub.get_message(
                ignore_subscribe_messages=True,
                timeout=SSE_POLL_TIMEOUT_SECONDS,
            )
            if message and message.get("type") == "message":
                data = message.get("data")
                if isinstance(data, bytes):
                    data = data.decode("utf-8")
                if isinstance(data, str):
                    yield format_event(data, event_type="sync.status")
                    last_heartbeat = time.monotonic()
                    continue

            now = time.monotonic()
            if now - last_heartbeat >= SSE_HEARTBEAT_SECONDS:
                yield format_comment("heartbeat")
                last_heartbeat = now
    finally:
        with suppress(Exception):
            pubsub.unsubscribe(_user_channel(user_id))
            pubsub.close()


# ---------------------------------------------------------------------------
# Convenience helpers for common state transitions
# ---------------------------------------------------------------------------


def emit_sync_started(
    user_id: str | UUID,
    provider: str,
    source: SyncSource | str,
    *,
    scope: SyncScope | str = SyncScope.LIVE,
    run_id: str | None = None,
    message: str | None = None,
    primary_user_id: UUID | None = None,
    metadata: dict[str, Any] | None = None,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
) -> SyncStatusEvent:
    """Open a sync run: emits the first event, stamping started_at as now.

    Callers pass run_id to group every later event of the same run under it. Omitting it
    allocates a fresh one, which only makes sense for a run that emits nothing else.
    """
    return emit_event(
        user_id=user_id,
        provider=provider,
        source=source,
        scope=scope,
        stage=SyncStage.STARTED,
        status=SyncStatus.IN_PROGRESS,
        run_id=run_id,
        message=message,
        primary_user_id=primary_user_id,
        metadata=metadata,
        window_start=window_start,
        window_end=window_end,
        started_at=datetime.now(timezone.utc),
    )


def emit_sync_progress(
    user_id: str | UUID,
    provider: str,
    source: SyncSource | str,
    *,
    run_id: str,
    stage: SyncStage | str = SyncStage.PROCESSING,
    message: str | None = None,
    progress_value: float | None = None,
    items_processed: int | None = None,
    items_total: int | None = None,
    metadata: dict[str, Any] | None = None,
) -> SyncStatusEvent:
    """Report mid-run progress without changing the run's outcome.

    Status stays IN_PROGRESS; only stage, counts and the 0..1 progress value move.

    Takes no scope, so progress never reaches Postgres: it is our highest-frequency event
    and carries nothing durable, since the terminal event has the final counts. Redis keeps
    it for 24h, which the stale sweep reads back as a liveness signal.
    """
    return emit_event(
        user_id=user_id,
        provider=provider,
        source=source,
        stage=stage,
        status=SyncStatus.IN_PROGRESS,
        run_id=run_id,
        message=message,
        progress=progress_value,
        items_processed=items_processed,
        items_total=items_total,
        metadata=metadata,
    )


def emit_sync_completed(
    user_id: str | UUID,
    provider: str,
    source: SyncSource | str,
    *,
    run_id: str,
    scope: SyncScope | str = SyncScope.LIVE,
    status: SyncStatus | str = SyncStatus.SUCCESS,
    message: str | None = None,
    items_processed: int | None = None,
    primary_user_id: UUID | None = None,
    metadata: dict[str, Any] | None = None,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
) -> SyncStatusEvent:
    """Close a sync run that finished, stamping ended_at as now.

    Finished is not the same as succeeded: pass status=PARTIAL when some types failed,
    or SKIPPED when the run was a no-op. FAILED belongs on emit_sync_failed instead.
    """
    if scope == SyncScope.HISTORICAL:
        # History just landed: rolled up now, not at the next 15-minute run.
        rollup_queue.roll_up_soon()
    return emit_event(
        user_id=user_id,
        provider=provider,
        source=source,
        scope=scope,
        stage=SyncStage.COMPLETED,
        status=status,
        run_id=run_id,
        message=message,
        items_processed=items_processed,
        primary_user_id=primary_user_id,
        progress=1.0,
        metadata=metadata,
        window_start=window_start,
        window_end=window_end,
        ended_at=datetime.now(timezone.utc),
    )


def emit_sync_failed(
    user_id: str | UUID,
    provider: str,
    source: SyncSource | str,
    *,
    run_id: str,
    error: str,
    scope: SyncScope | str = SyncScope.LIVE,
    message: str | None = None,
    primary_user_id: UUID | None = None,
    metadata: dict[str, Any] | None = None,
) -> SyncStatusEvent:
    """Close a sync run that raised, stamping ended_at as now.

    For a run that ended without ever reporting an outcome, leave it open and let the
    stale-run sweep close it as STALE. Failed means we know it failed.
    """
    return emit_event(
        user_id=user_id,
        provider=provider,
        source=source,
        scope=scope,
        stage=SyncStage.FAILED,
        status=SyncStatus.FAILED,
        run_id=run_id,
        error=error,
        message=message,
        primary_user_id=primary_user_id,
        metadata=metadata,
        ended_at=datetime.now(timezone.utc),
    )


def emit_sync_cancelled(
    user_id: str | UUID,
    provider: str,
    source: SyncSource | str,
    *,
    run_id: str,
    scope: SyncScope | str = SyncScope.LIVE,
    message: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> SyncStatusEvent:
    """Close a sync run that was deliberately stopped before finishing.

    Cancelled is a reported outcome, unlike the STALE the sweep assigns: we know
    the run stopped and why.
    """
    return emit_event(
        user_id=user_id,
        provider=provider,
        source=source,
        scope=scope,
        stage=SyncStage.CANCELLED,
        status=SyncStatus.CANCELLED,
        run_id=run_id,
        message=message,
        metadata=metadata,
        ended_at=datetime.now(timezone.utc),
    )


def emit_webhook_delivered(
    user_id: str | UUID,
    provider: str,
    *,
    status: SyncStatus,
    items_processed: int | None = None,
    message: str | None = None,
    error: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> SyncStatusEvent:
    """Record a single webhook delivery as a self-contained sync run.

    Webhook processing is a one-shot operation (no separate started/progress
    events), so this emits a single terminal event carrying both
    ``started_at`` and ``ended_at`` set to now. ``source`` is always
    :data:`SyncSource.WEBHOOK`.

    ``status`` should be SUCCESS/PARTIAL when data was saved, FAILED on error,
    or SKIPPED for delivered-but-no-op events (ignored / duplicate).
    """
    now = datetime.now(timezone.utc)
    stage = SyncStage.FAILED if status == SyncStatus.FAILED else SyncStage.COMPLETED
    return emit_event(
        user_id=user_id,
        provider=provider,
        source=SyncSource.WEBHOOK,
        stage=stage,
        status=status,
        run_id=new_run_id("wh"),
        message=message,
        items_processed=items_processed,
        error=error,
        metadata=metadata,
        started_at=now,
        ended_at=now,
    )
