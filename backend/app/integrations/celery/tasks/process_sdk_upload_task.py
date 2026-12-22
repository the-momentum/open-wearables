import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

from botocore.exceptions import ClientError
from celery import Task, shared_task
from celery.exceptions import Reject
from sqlalchemy.orm import Session

from app.config import settings
from app.constants.celery_tasks import CeleryTask
from app.constants.sdk_providers import SDK_PROVIDERS
from app.constants.series_types.sdk.reproductive_health import SDK_TYPE_TO_REPRODUCTIVE_HEALTH_TYPE
from app.database import SessionLocal
from app.integrations import rollup_queue
from app.models import User
from app.repositories.sdk_batch_repository import CLOSED_BATCH_STATUSES, BatchState, sdk_batch_repository
from app.repositories.user_repository import UserRepository
from app.schemas.enums import ProviderName, SdkBatchStatus
from app.schemas.sync_status import (
    DataTypeKind,
    DataTypeOutcome,
    SyncRunContext,
    SyncScope,
    SyncSource,
    SyncStatus,
)
from app.services.raw_payload_storage import delete_payload_from_s3, get_payload_from_s3
from app.services.sdk.import_service import (
    ImportService as SDKImportService,
)
from app.services.sdk.import_service import SdkBatchClosedError
from app.services.sdk.import_service import (
    import_service as sdk_import_service,
)
from app.services.sync_status_service import (
    emit_sync_cancelled,
    emit_sync_completed,
    emit_sync_failed,
    emit_sync_started,
    try_record_data_types,
)
from app.services.user_connection_service import user_connection_service
from app.utils.context import sync_run_context
from app.utils.exceptions import ConfigurationError, is_transient_error, public_error_text
from app.utils.structured_logging import get_logger
from app.utils.uuids import as_uuid

logger = get_logger(__name__)

# Retries of a stored batch after a transient failure, about 15 minutes in all
MAX_RETRIES = 5
RETRY_BASE_SECONDS = 30
# The longest wait between two attempts, so a retry never sits in a worker past the broker's visibility timeout.
MAX_RETRY_COUNTDOWN_SECONDS = 600
# A batch whose body travels in the message gets one immediate retry only (a deadlock, a dropped
# connection). Waiting retries are ETA messages the worker keeps in memory, so during an outage
# they would pull the inline backlog (about 84 KB each) out of Redis into the worker.
INLINE_MAX_RETRIES = 1
# Stored on the batch record; a database error's text is reduced by public_error_text first.
MAX_ERROR_LENGTH = 1000


def _get_import_service(provider: str) -> SDKImportService:
    if provider in SDK_PROVIDERS:
        return sdk_import_service
    raise ValueError(f"Unsupported provider: {provider}")


def _batch_outcomes(
    types: list[str],
    spans: dict[str, tuple[datetime, datetime]],
    workouts_saved: int,
    sleep_saved: int,
    scope: SyncScope,
) -> list[DataTypeOutcome]:
    """What this batch wrote, per data type.

    types holds series type slugs only, since the importer collects it from the samples it
    writes. Workouts and sleep are event records counted separately, so they would go
    unrecorded without their own entries; reproductive health types come from spans.

    A historical export gets each type's verdict from the SDK's own end event, so a batch
    reports IN_PROGRESS and leaves the outcome to it — the two arrive in either order, and
    a batch claiming success would otherwise bury a reported failure. A live batch is the
    only report there will be, so it is its own verdict.

    A historical batch skips series filled from workouts: no end event would ever close them.
    """
    historical = scope == SyncScope.HISTORICAL
    status = SyncStatus.IN_PROGRESS if historical else SyncStatus.SUCCESS
    reported = [(data_type, DataTypeKind.SERIES, 0) for data_type in types if not historical or data_type in spans]
    reported += [
        (name, DataTypeKind.EVENT, saved)
        for name, saved in (("workouts", workouts_saved), ("sleep", sleep_saved))
        if saved
    ]
    # Under the device's own name, the one its end event uses, so the export sees each of them in flight.
    reported += [(name, DataTypeKind.EVENT, 0) for name in spans if name in SDK_TYPE_TO_REPRODUCTIVE_HEALTH_TYPE]
    outcomes = []
    for data_type, kind, saved in reported:
        start, end = spans.get(data_type, (None, None))
        outcomes.append(
            DataTypeOutcome(
                data_type=data_type,
                kind=kind,
                status=status,
                items_inserted=saved,
                covered_start=start,
                covered_end=end,
            )
        )
    return outcomes


@shared_task(
    name=CeleryTask.PROCESS_SDK_UPLOAD,
    bind=True,
    # Early ack on purpose. sdk_sync runs on a threads pool, so a batch that crashes the worker
    # would take every queue on it down again on each redelivery, with no delivery limit. A
    # batch with a stored body that a dead worker never finished is queued again by the sweep.
    max_retries=MAX_RETRIES,
)
def process_sdk_upload(
    self: Task,
    content: str | None,
    content_type: str,
    user_id: str,
    provider: str,
    batch_id: str | None = None,
    payload_ref: str | None = None,
    sync_session_id: str | None = None,
    sync_type: str | None = None,
) -> dict[str, Any]:
    """
    Process SDK data import asynchronously.

    A transient failure (database, Redis, object storage) is retried: with backoff when the
    body is stored (``payload_ref``), the retry then carries only the reference; once right away
    when it is inline. A stored batch that runs out of retries stays ``received`` for the
    requeue sweep. Anything else fails the batch, which is recorded on its ``sdk_batch`` row.
    A batch may run again, or after newer ones: writes upsert or skip what is stored, and samples
    newer batches wrote are kept (see ``batch_order``).

    Args:
        content: The request content as string (JSON or multipart data). None when the
            payload was offloaded to S3 - see ``payload_ref``.
        content_type: The content type header value
        user_id: User ID to associate with the data
        provider: Import provider - "apple", "samsung", "health_connect"
        batch_id: Unique batch identifier for tracking (optional for backwards compatibility)
        payload_ref: ``s3://bucket/key`` of the stored payload: the offloaded body, or its raw
            payload archive. When ``content`` is None the body is loaded from S3 here, so it
            never travels through the broker.
        sync_session_id: Device-generated id shared by every batch of one historical
            export. Absent on SDK versions that do not send it yet.
        sync_type: Whether this batch belongs to a historical export or to live sync.

    Returns:
        Dictionary with status_code and response message
    """
    # Generate batch_id if not provided (backwards compatibility)
    if not batch_id:
        batch_id = str(uuid.uuid4())

    # Validate user_id format
    try:
        user_uuid = UUID(user_id)
    except ValueError:
        logger.warning(
            "Invalid user_id format",
            provider=provider,
            action="validate_user_id",
            batch_id=batch_id,
            user_id=user_id,
        )
        return {"status": "error", "reason": "invalid_user_id", "batch_id": batch_id}

    batch_uuid = as_uuid(batch_id)
    run = sdk_run_context(batch_id, sync_session_id, sync_type)

    try:
        return _process_batch(
            content,
            content_type,
            user_id,
            user_uuid,
            provider,
            batch_id,
            batch_uuid,
            payload_ref,
            run,
            first_attempt=self.request.retries == 0,
        )
    except SdkBatchClosedError as closed:
        if closed.status == SdkBatchStatus.INGESTED:
            # A redelivery, or a sweep requeue that raced the first attempt. Its payload may already be gone.
            logger.info(
                "SDK batch already ingested; skipping",
                provider=provider,
                action="sdk_batch_already_ingested",
                batch_id=batch_id,
                user_id=user_id,
            )
            return {"status": "skipped", "reason": "already_ingested", "batch_id": batch_id}
        logger.info(
            "SDK batch discarded: the user deleted the provider's data after it arrived",
            provider=provider,
            action="sdk_batch_discarded",
            batch_id=batch_id,
            user_id=user_id,
        )
        if payload_ref and settings.raw_payload_storage == "disabled":
            delete_payload_from_s3(payload_ref)
        emit_sync_cancelled(
            user_uuid,
            provider,
            run.source,
            scope=run.scope,
            run_id=run.run_id,
            message=f"{provider.capitalize()} batch dropped: its data was deleted after the upload",
            metadata={"batch_id": batch_id},
        )
        return {"status": "skipped", "reason": "discarded", "batch_id": batch_id}
    except Exception as exc:
        error = public_error_text(exc)[:MAX_ERROR_LENGTH]
        stored = payload_ref is not None
        # A worker without its S3 settings can't read a stored body, but the next one may
        recoverable = is_transient_error(exc) or (stored and isinstance(exc, ConfigurationError))
        transient = recoverable and not self.request.called_directly
        retry_limit = (self.max_retries or 0) if stored else min(INLINE_MAX_RETRIES, self.max_retries or 0)
        if transient and self.request.retries < retry_limit:
            countdown = min(RETRY_BASE_SECONDS * 2**self.request.retries, MAX_RETRY_COUNTDOWN_SECONDS) if stored else 0
            logger.warning(
                "SDK batch failed transiently; retrying",
                provider=provider,
                action="sdk_batch_retry",
                batch_id=batch_id,
                user_id=user_id,
                attempt=self.request.retries + 1,
                countdown=countdown,
                error=error,
            )
            if batch_uuid is not None:
                _update_batch(batch_uuid, lambda db: sdk_batch_repository.record_retry(db, batch_uuid, error))
            try:
                raise self.retry(
                    exc=exc,
                    countdown=countdown,
                    args=(),
                    kwargs={
                        "content": None if stored else content,
                        "content_type": content_type,
                        "user_id": user_id,
                        "provider": provider,
                        "batch_id": batch_id,
                        "payload_ref": payload_ref,
                        "sync_session_id": sync_session_id,
                        "sync_type": sync_type,
                    },
                ) from exc
            except Reject:
                # Celery raises it when the retry could not be queued, and would drop the task without a trace
                logger.warning(
                    "Could not queue the SDK batch retry",
                    provider=provider,
                    action="sdk_batch_retry_not_queued",
                    batch_id=batch_id,
                    user_id=user_id,
                )

        if transient and stored and batch_uuid is not None and not _has_no_record(batch_uuid):
            # The body is still stored, so the sweep queues the batch again once the outage is over.
            logger.warning(
                "SDK batch not retried any further; left to the requeue sweep",
                provider=provider,
                action="sdk_batch_retries_exhausted",
                batch_id=batch_id,
                user_id=user_id,
                error=error,
            )
            _update_batch(batch_uuid, lambda db: sdk_batch_repository.record_retry(db, batch_uuid, error))
            raise

        if batch_uuid is not None:
            _update_batch(batch_uuid, lambda db: sdk_batch_repository.mark_failed(db, batch_uuid, error))
        emit_sync_failed(
            user_uuid,
            provider,
            run.source,
            scope=run.scope,
            run_id=run.run_id,
            error=error,
            message=f"{provider.capitalize()} batch failed",
            metadata={"batch_id": batch_id},
        )
        raise


def _process_batch(
    content: str | None,
    content_type: str,
    user_id: str,
    user_uuid: UUID,
    provider: str,
    batch_id: str,
    batch_uuid: UUID | None,
    payload_ref: str | None,
    run: SyncRunContext,
    *,
    first_attempt: bool,
) -> dict[str, Any]:
    state = _batch_state(batch_uuid) if batch_uuid is not None else None
    if state is not None and state.status in CLOSED_BATCH_STATUSES:
        raise SdkBatchClosedError(state.status)

    # Payload was offloaded to S3, so the body never travelled through the broker. A read
    # failure propagates: boto3 has already retried the transient cases, and the task
    # retries what is left of them.
    if content is None and payload_ref:
        try:
            content = get_payload_from_s3(payload_ref)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") not in {"NoSuchKey", "404"}:
                raise
            # Usually a duplicate delivery whose first run ingested the batch and deleted the body.
            state = _batch_state(batch_uuid) if batch_uuid is not None else None
            if state is not None and state.status == SdkBatchStatus.INGESTED:
                return {"status": "skipped", "reason": "already_ingested", "batch_id": batch_id}
            logger.warning(
                "SDK payload no longer in S3",
                provider=provider,
                action="load_payload_ref",
                batch_id=batch_id,
                user_id=user_id,
                payload_ref=payload_ref,
            )
            if batch_uuid is not None:
                _update_batch(
                    batch_uuid, lambda db: sdk_batch_repository.mark_failed(db, batch_uuid, "missing_payload")
                )
            return {"status": "error", "reason": "missing_payload", "batch_id": batch_id}
        except Exception:
            logger.error(
                "Failed to load SDK payload from S3",
                provider=provider,
                action="load_payload_ref",
                batch_id=batch_id,
                user_id=user_id,
                payload_ref=payload_ref,
            )
            raise

    if content is None:
        logger.warning(
            "No payload content or reference provided",
            provider=provider,
            action="validate_payload_present",
            batch_id=batch_id,
            user_id=user_id,
        )
        if batch_uuid is not None:
            _update_batch(batch_uuid, lambda db: sdk_batch_repository.mark_failed(db, batch_uuid, "missing_payload"))
        return {"status": "error", "reason": "missing_payload", "batch_id": batch_id}

    # Validate user exists before processing
    with SessionLocal() as db:
        user_repo = UserRepository(User)
        if not user_repo.get(db, user_uuid):
            logger.warning(
                "Skipping import for non-existent user",
                provider=provider,
                action="validate_user_exists",
                batch_id=batch_id,
                user_id=user_id,
            )
            return {"status": "skipped", "reason": "user_not_found", "batch_id": batch_id}

    # Log task start
    logger.info(
        "SDK sync batch processing started",
        action=f"{provider}_batch_processing_start",
        batch_id=batch_id,
        user_id=user_id,
        provider=provider,
    )

    with (
        sync_run_context(run),
        SessionLocal() as db,
    ):
        # Ensure SDK connection exists for this user (SDK-based, no OAuth tokens).
        # Goes through the service so a new/reactivated connection emits connection.created.
        # The state is read again under the lock: loading the body can take long enough for a disconnect.
        if provider in ProviderName:
            sdk_batch_repository.lock(db, user_uuid, provider)
        state = sdk_batch_repository.get_state(db, batch_uuid) if batch_uuid is not None else None
        if state is not None and state.status in CLOSED_BATCH_STATUSES:
            raise SdkBatchClosedError(state.status)
        if state is None or not state.connection_revoked:
            user_connection_service.ensure_sdk_connection(db, user_uuid, provider)
        db.commit()

        # Not before the check above: another delivery of the batch may have finished the run already
        if first_attempt:
            emit_sync_started(
                user_uuid,
                provider,
                run.source,
                scope=run.scope,
                run_id=run.run_id,
                message=f"Processing {provider} SDK batch",
                metadata={"batch_id": batch_id},
            )

        # Select the appropriate import service based on source
        import_service = _get_import_service(provider)

        response = import_service.import_data_from_request(db, content, content_type, user_id, batch_id=batch_id)
        result = response.model_dump()

        # Log processing completion with results
        logger.info(
            "SDK sync batch processing completed",
            action=f"{provider}_batch_processing_complete",
            batch_id=batch_id,
            user_id=user_id,
            provider=provider,
            status_code=result.get("status_code"),
            response=result.get("response"),
            # Include counts from result if available
            records_saved=result.get("records_saved", 0),
            workouts_saved=result.get("workouts_saved", 0),
            sleep_saved=result.get("sleep_saved", 0),
        )

        status_code = result.get("status_code", 200)
        records_saved = int(result.get("records_saved", 0) or 0)
        records_inserted = int(result.get("records_inserted", 0) or 0)
        records_updated = int(result.get("records_updated", 0) or 0)
        workouts_saved = int(result.get("workouts_saved", 0) or 0)
        sleep_saved = int(result.get("sleep_saved", 0) or 0)
        dropped_count = int(result.get("dropped_count", 0) or 0)
        types = result.get("types") or []
        items_total = records_saved + workouts_saved + sleep_saved

        if isinstance(status_code, int) and 200 <= status_code < 300:
            recorded = batch_uuid is None or _update_batch(
                batch_uuid, lambda db: sdk_batch_repository.mark_ingested(db, batch_uuid)
            )
            # The data is committed, so a failure from here on must not send the batch into a retry:
            # the retry would find it ingested and skip everything below.
            try:
                if items_total:
                    # The SDK sends no day values of its own: its days and summaries are ours, so roll them up now.
                    rollup_queue.roll_up_soon()
                # Same wording as webhook_push_task; records_saved counts samples submitted.
                message = f"{provider.capitalize()} batch saved: {records_inserted} new, {records_updated} updated"
                if dropped_count:
                    message += f" ({dropped_count} record(s) dropped by validation)"
                emit_sync_completed(
                    user_uuid,
                    provider,
                    run.source,
                    scope=run.scope,
                    run_id=run.run_id,
                    status=SyncStatus.SUCCESS,
                    message=message,
                    items_processed=items_total,
                    metadata={
                        "batch_id": batch_id,
                        "records_saved": records_saved,
                        "inserted": records_inserted,
                        "updated": records_updated,
                        "workouts_saved": workouts_saved,
                        "sleep_saved": sleep_saved,
                        "types": types,
                        "dropped_count": dropped_count,
                    },
                )
                try_record_data_types(
                    run.run_id,
                    _batch_outcomes(types, response.spans, workouts_saved, sleep_saved, run.scope),
                    scope=run.scope,
                )
                if payload_ref and settings.raw_payload_storage == "disabled" and recorded:
                    # Transport-only copy and the data is committed, so drop it. A failed batch
                    # keeps its payload for diagnosis, and so does one whose record still says
                    # received: the sweep would requeue it and find no body.
                    delete_payload_from_s3(payload_ref)
            except Exception as e:
                logger.error(
                    "SDK batch ingested, but a follow-up step failed",
                    exc_info=e,
                    provider=provider,
                    action="sdk_batch_post_ingest_failed",
                    batch_id=batch_id,
                    user_id=user_id,
                )
        else:
            if batch_uuid is not None:
                error = str(result.get("response", "Unknown error"))[:MAX_ERROR_LENGTH]
                _update_batch(batch_uuid, lambda db: sdk_batch_repository.mark_failed(db, batch_uuid, error))
            emit_sync_failed(
                user_uuid,
                provider,
                run.source,
                scope=run.scope,
                run_id=run.run_id,
                error=str(result.get("response", "Unknown error")),
                message=f"{provider.capitalize()} batch failed",
                metadata={"batch_id": batch_id, "status_code": status_code},
            )

        return {**result, "batch_id": batch_id}


def sdk_run_context(batch_id: str, sync_session_id: str | None, sync_type: str | None) -> SyncRunContext:
    """A historical export spans many batches, so its run is keyed by the device's session id. Without one the
    batch is its own run, which is why live syncs are not persisted."""
    historical = sync_type == SyncScope.HISTORICAL and bool(sync_session_id)
    return SyncRunContext(
        run_id=f"sdk_{sync_session_id}" if historical else batch_id,
        source=SyncSource.SDK,
        scope=SyncScope.HISTORICAL if historical else SyncScope.LIVE,
    )


def _batch_state(batch_uuid: UUID) -> BatchState | None:
    """None when the batch has no record, as an API older than the records queued it. A failed lookup raises: going
    on without the state could bring back deleted data."""
    with SessionLocal() as db:
        return sdk_batch_repository.get_state(db, batch_uuid)


def _has_no_record(batch_uuid: UUID) -> bool:
    """Whether the sweep can't see the batch, as an API older than the records queued it. False when unsure."""
    try:
        with SessionLocal() as db:
            return sdk_batch_repository.get_state(db, batch_uuid) is None
    except Exception:
        return False


def _update_batch(batch_uuid: UUID, change: Callable[[Session], None]) -> bool:
    """Best-effort: a batch record that could not be updated must not turn an outcome into a different one."""
    try:
        with SessionLocal() as db:
            change(db)
        return True
    except Exception as e:
        logger.warning("Could not update SDK batch record", exc_info=e, batch_id=str(batch_uuid))
        return False
