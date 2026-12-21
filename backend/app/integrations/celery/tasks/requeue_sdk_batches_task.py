import time
from datetime import datetime, timedelta, timezone

from celery import shared_task

from app.config import settings
from app.constants.celery_tasks import CeleryTask
from app.database import SessionLocal
from app.integrations.celery.tasks.process_sdk_upload_task import process_sdk_upload
from app.repositories.sdk_batch_repository import sdk_batch_repository
from app.schemas.enums import SdkBatchStatus
from app.utils.structured_logging import get_logger

logger = get_logger(__name__)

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
    stored payload can be queued again; an inline body went down with its message. Replaying a
    batch that did get in is harmless, as the write paths upsert.
    """
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(minutes=settings.sdk_batch_stale_after_minutes)

    with SessionLocal() as db:
        claimed = sdk_batch_repository.claim_stale(
            db, cutoff, settings.sdk_batch_sweep_limit, settings.sdk_batch_max_requeues
        )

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

    purged = _purge(now)

    if requeued or purged:
        logger.info(
            "SDK batch sweep complete",
            action="sdk_batch_sweep_complete",
            requeued=requeued,
            purged=purged,
        )
    return {"requeued": requeued, "purged": purged}


def _purge(now: datetime) -> int:
    rules = (
        ((SdkBatchStatus.INGESTED,), now - timedelta(hours=settings.sdk_batch_ingested_retention_hours)),
        # A received batch this old was never finished: with an inline body it cannot be, and an
        # offloaded one was marked failed by the requeue limit long before.
        (
            (SdkBatchStatus.FAILED, SdkBatchStatus.RECEIVED),
            now - timedelta(days=settings.sdk_batch_failed_retention_days),
        ),
    )
    purged = 0
    deadline = time.monotonic() + PURGE_TIME_BUDGET_SECONDS
    with SessionLocal() as db:
        for statuses, cutoff in rules:
            while time.monotonic() < deadline:
                deleted = sdk_batch_repository.purge(db, statuses, cutoff, PURGE_CHUNK)
                purged += deleted
                if deleted < PURGE_CHUNK:
                    break
    return purged
