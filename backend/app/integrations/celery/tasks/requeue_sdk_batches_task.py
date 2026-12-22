import time
from datetime import datetime, timedelta, timezone

from celery import shared_task

from app.config import settings
from app.constants.celery_tasks import CeleryTask
from app.database import SessionLocal
from app.integrations.celery.tasks.process_sdk_upload_task import process_sdk_upload, sdk_run_context
from app.repositories.sdk_batch_repository import ClaimedBatch, sdk_batch_repository
from app.schemas.enums import SdkBatchStatus
from app.services.sync_status_service import emit_sync_failed
from app.utils.structured_logging import get_logger

logger = get_logger(__name__)

# Batches one claim takes. A sweep claims until none is left or it runs out of time.
CLAIM_CHUNK = 500
CLAIM_TIME_BUDGET_SECONDS = 300
# How long the record of an ingested batch is kept when no older batch needs it
INGESTED_RETENTION = timedelta(hours=24)

# Rows one purge statement deletes, so no single transaction runs long. A sweep keeps deleting
# chunks until it runs out of rows or of time, so purging keeps up with the insert rate instead of
# stopping at a fixed row count, while still leaving room before the next sweep.
PURGE_CHUNK = 5_000
PURGE_TIME_BUDGET_SECONDS = 120


@shared_task(name=CeleryTask.REQUEUE_SDK_BATCHES)
def requeue_sdk_batches() -> dict[str, int]:
    """Queue again the stored SDK batches that went quiet without being ingested, and purge old records.

    A batch is quiet once nothing touched its record for sdk_batch_stale_after_minutes: its
    message was lost (Redis restart, eviction, a worker killed mid-batch), it ran out of retries
    during an outage, or it failed in a way the task never got to record. Only batches with a
    stored payload can be queued again; an inline body went down with its message.
    """
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(minutes=settings.sdk_batch_stale_after_minutes)

    requeued = 0
    given_up = 0
    deadline = time.monotonic() + CLAIM_TIME_BUDGET_SECONDS
    while time.monotonic() < deadline:
        with SessionLocal() as db:
            stale = sdk_batch_repository.claim_stale(db, cutoff, CLAIM_CHUNK, settings.sdk_batch_max_requeues)
        requeued += _requeue(stale.claimed)
        for batch in stale.given_up:
            _report_given_up(batch)
        given_up += len(stale.given_up)
        if len(stale.claimed) + len(stale.given_up) < CLAIM_CHUNK:
            break

    purged = _purge(now)

    if requeued or given_up or purged:
        logger.info(
            "SDK batch sweep complete",
            action="sdk_batch_sweep_complete",
            requeued=requeued,
            given_up=given_up,
            purged=purged,
        )
    return {"requeued": requeued, "given_up": given_up, "purged": purged}


def _requeue(claimed: list[ClaimedBatch]) -> int:
    requeued = 0
    for batch in claimed:
        try:
            process_sdk_upload.delay(
                content=None,
                content_type="application/json",
                user_id=str(batch.user_id),
                provider=batch.provider,
                batch_id=str(batch.batch_id),
                payload_ref=batch.payload_ref,
                sync_session_id=batch.sync_session_id,
                sync_type=batch.sync_type,
            )
            requeued += 1
        except Exception as e:
            # The claim stands, so the batch comes up again after another stale period.
            logger.warning(
                "Could not requeue SDK batch",
                exc_info=e,
                action="sdk_batch_requeue_failed",
                batch_id=str(batch.batch_id),
            )

    return requeued


def _report_given_up(batch: ClaimedBatch) -> None:
    logger.error(
        "SDK batch given up after its last requeue",
        action="sdk_batch_given_up",
        batch_id=str(batch.batch_id),
        user_id=str(batch.user_id),
        provider=batch.provider,
        payload_ref=batch.payload_ref,
    )
    run = sdk_run_context(str(batch.batch_id), batch.sync_session_id, batch.sync_type)
    emit_sync_failed(
        batch.user_id,
        batch.provider,
        run.source,
        scope=run.scope,
        run_id=run.run_id,
        error="Not ingested after the last requeue",
        message=f"{batch.provider.capitalize()} batch failed",
        metadata={"batch_id": str(batch.batch_id)},
    )


def _purge(now: datetime) -> int:
    # An older batch that still runs has to find what newer ones wrote, so those records stay as long as its own does.
    last_run = timedelta(minutes=settings.sdk_batch_stale_after_minutes) * (settings.sdk_batch_max_requeues + 2)
    kept = max(timedelta(days=settings.sdk_batch_failed_retention_days), last_run)
    rules = (
        ((SdkBatchStatus.INGESTED,), now - INGESTED_RETENTION, True),
        # A received batch this old was never finished: with an inline body it cannot be, and an
        # offloaded one was marked failed by the requeue limit long before.
        (tuple(SdkBatchStatus), now - kept, False),
    )
    purged = 0
    deadline = time.monotonic() + PURGE_TIME_BUDGET_SECONDS
    with SessionLocal() as db:
        for statuses, cutoff, keep_written in rules:
            while time.monotonic() < deadline:
                deleted = sdk_batch_repository.purge(db, statuses, cutoff, PURGE_CHUNK, keep_written=keep_written)
                purged += deleted
                if deleted < PURGE_CHUNK:
                    break
    return purged
