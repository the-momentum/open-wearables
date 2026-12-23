import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from uuid import UUID

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import Connection, event, text
from sqlalchemy.orm import Session, SessionTransaction

from app.constants.celery_tasks import CeleryTask
from app.database import SessionLocal
from app.integrations import redis_lock
from app.integrations.redis_client import get_redis_client
from app.models import DataMigration
from app.repositories.data_migration_repository import DataMigrationRepository
from app.repositories.series_short_id_repository import BEFORE_FIRST, SampleKey, SeriesShortIdRepository
from app.utils.structured_logging import get_logger

logger = get_logger(__name__)

MIGRATION = "series_short_ids"
STARTED = f"{MIGRATION}:started"
_LOCK_KEY = f"{MIGRATION}:lock"
_STATE_KEY = f"{MIGRATION}:state"
# Extended after every batch, so it only runs out on a holder that stopped making progress.
_LOCK_TTL_SECONDS = 600
# Work per run; the task then queues the next one, so no single run holds a worker for long.
_BUDGET_SECONDS = 240
BATCH_ROWS = 10_000
_SOURCES_PER_QUERY = 100
# After each batch the run rests half as long as the batch took, leaving the database a third of its time.
REST_PER_BATCH = 0.5
# A batch that fails (most often a lock held by a sync) is tried again by the next run before its source is skipped.
ATTEMPTS = 3
_FIRST = UUID(int=0)


@dataclass(frozen=True)
class RewriteState:
    """Where the pass is: the source it works on or finished last, the last key done in it (None once the source is
    done), what the pass did so far and how often the next batch failed."""

    source: UUID = _FIRST
    key: SampleKey | None = None
    rows: int = 0
    failed: int = 0
    attempts: int = 0

    def dumps(self) -> str:
        key = [self.key.series_type_definition_id, self.key.recorded_at.isoformat()] if self.key else None
        return json.dumps({**asdict(self), "source": str(self.source), "key": key})

    @classmethod
    def loads(cls, raw: str | bytes | None) -> "RewriteState":
        if not raw:
            return cls()
        data = json.loads(raw)
        key = SampleKey(data["key"][0], datetime.fromisoformat(data["key"][1])) if data["key"] else None
        return cls(UUID(data["source"]), key, data["rows"], data["failed"], data["attempts"])


@shared_task(name=CeleryTask.REWRITE_SERIES_SHORT_IDS, soft_time_limit=330, time_limit=360)
def rewrite_series_short_ids() -> dict:
    """Fill short ids for a few minutes, then queue the next run until every source is done. Beat queues it every
    15 minutes too, so a lost run picks up again; one run at a time."""
    token = redis_lock.acquire(_LOCK_KEY, _LOCK_TTL_SECONDS)
    if token is None:
        return {"skipped": "previous_run_in_progress"}
    try:
        with SessionLocal() as db:
            bound_statements(db)
            migrations = DataMigrationRepository()
            if migrations.is_completed(db, MIGRATION):
                return {"skipped": "done"}
            if not migrations.is_completed(db, STARTED):
                # A checkpoint left from before a downgrade would skip rows the new pass has to fill
                get_redis_client().delete(_STATE_KEY)
                migrations.mark_completed(db, STARTED)
                db.commit()
            state, finished = rewrite(
                db, _BUDGET_SECONDS, keep_alive=lambda: redis_lock.extend(_LOCK_KEY, token, _LOCK_TTL_SECONDS)
            )
            if finished:
                _finish(db, state)
    finally:
        redis_lock.release(_LOCK_KEY, token)
    if not finished:
        rewrite_series_short_ids.apply_async(countdown=5)
    return {"finished": finished, "rows": state.rows, "failed": state.failed}


def rewrite(
    db: Session, budget_seconds: float, keep_alive: Callable[[], bool] = lambda: True
) -> tuple[RewriteState, bool]:
    """Fill the sources' samples from where the pass stands until the budget is spent or the lock is lost; True once
    the pass reached the last source. Commits per batch; a failed batch ends the run, and a source that fails
    ATTEMPTS times in a row is skipped and counted."""
    deadline = time.monotonic() + budget_seconds
    redis = get_redis_client()
    state = RewriteState.loads(redis.get(_STATE_KEY))
    repo = SeriesShortIdRepository()
    started_rows = state.rows

    def spent() -> bool:
        return time.monotonic() >= deadline or not keep_alive()

    while sources := repo.sources(db, state.source if state.key is None else _before(state.source), _SOURCES_PER_QUERY):
        for source in sources:
            key = state.key if source.id == state.source and state.key else BEFORE_FIRST
            try:
                while key is not None:
                    began = time.monotonic()
                    key, rows = repo.fill_batch(db, source, key, BATCH_ROWS)
                    db.commit()
                    state = replace(state, source=source.id, key=key, rows=state.rows + rows, attempts=0)
                    redis.set(_STATE_KEY, state.dumps())
                    now = time.monotonic()
                    time.sleep(max(0.0, min((now - began) * REST_PER_BATCH, deadline - now)))
                    if key is not None and spent():
                        _log_run(state, started_rows, finished=False)
                        return state, False
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:
                db.rollback()
                logger.warning("Short id rewrite: a batch failed", exc_info=exc, data_source_id=str(source.id))
                if state.attempts + 1 < ATTEMPTS:
                    state = replace(state, attempts=state.attempts + 1)
                    redis.set(_STATE_KEY, state.dumps())
                    _log_run(state, started_rows, finished=False)
                    return state, False
                logger.error("Short id rewrite: a data source skipped", exc_info=exc, data_source_id=str(source.id))
                state = replace(state, source=source.id, key=None, failed=state.failed + 1, attempts=0)
                redis.set(_STATE_KEY, state.dumps())
            if spent():
                _log_run(state, started_rows, finished=False)
                return state, False
    _log_run(state, started_rows, finished=True)
    return state, True


def _finish(db: Session, state: RewriteState) -> None:
    """Record the pass as done, or, when a source failed, start it over so the next one retries what was left."""
    if state.failed:
        get_redis_client().delete(_STATE_KEY)
        return
    # Locked, so a downgrade deleting it meanwhile either comes first or also deletes the marker written here
    started = db.get(DataMigration, STARTED, with_for_update={"read": True})
    if started is None:
        db.rollback()
        return
    DataMigrationRepository().mark_completed(db, MIGRATION)
    db.commit()
    get_redis_client().delete(_STATE_KEY)
    size = db.execute(text("SELECT pg_total_relation_size('series_sample')")).scalar()
    logger.info(
        "Short id rewrite: done",
        rows=state.rows,
        hours=round((time.time() - started.created_at.timestamp()) / 3600, 2),
        series_sample_bytes=size,
    )


def _log_run(state: RewriteState, started_rows: int, finished: bool) -> None:
    logger.info(
        "Short id rewrite: run ended",
        finished=finished,
        rows=state.rows - started_rows,
        total_rows=state.rows,
        failed=state.failed,
        data_source_id=str(state.source),
    )


def _before(source: UUID) -> UUID:
    """The id just below ``source``, so the next page of sources starts with the one left halfway."""
    return UUID(int=source.int - 1)


def bound_statements(db: Session) -> None:
    """A live sync holding a sample's lock fails that source for this pass instead of stalling the run."""

    @event.listens_for(db, "after_begin")
    def _set_limits(_session: Session, _transaction: SessionTransaction, connection: Connection) -> None:
        connection.exec_driver_sql("SET LOCAL lock_timeout = '10s'")
        connection.exec_driver_sql("SET LOCAL statement_timeout = '120s'")
