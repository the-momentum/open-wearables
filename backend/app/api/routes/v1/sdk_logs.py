import uuid
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, status

from app.constants.sdk_providers import normalize_sdk_provider
from app.constants.series_types.sdk import get_series_type_from_metric_type
from app.schemas.providers.mobile_sdk import SDKLogEventType, SDKLogRequest
from app.schemas.responses.upload import UploadDataResponse
from app.schemas.sync_status import (
    DataTypeKind,
    DataTypeOutcome,
    SyncScope,
    SyncSource,
    SyncStatus,
)
from app.services.raw_payload_storage import store_raw_payload
from app.services.sync_status_service import emit_sync_started, try_record_data_types
from app.utils.auth import SDKAuthDep
from app.utils.sdk_request_metadata import sdk_request_metadata
from app.utils.structured_logging import get_logger

logger = get_logger(__name__)

router = APIRouter()

# Only for single-outcome batches: the SDK posts one event plus a device_state snapshot,
# so this flattens onto the line already emitted rather than adding any.
_MAX_FLATTENED_EVENTS = 2


def _event_fields(body: SDKLogRequest) -> dict[str, Any]:
    """Per-event fields worth having queryable in the deployment logs.

    Without these the log records only that an event arrived, so per-type outcomes and
    the foreground/background split are readable only by fetching the S3 payload.
    durationMs is left out: the SDK measures it from the start of the whole run, so every
    type in a run reports the same value.
    """
    fields: dict[str, Any] = {}
    # Several outcomes in one batch cannot share these fields without overwriting
    # each other, so they stay in the stored payload only.
    outcome_count = sum(event.eventType == SDKLogEventType.HISTORICAL_TYPE_SYNC_END for event in body.events)
    flatten_outcome = len(body.events) <= _MAX_FLATTENED_EVENTS and outcome_count == 1

    for event in body.events:
        match event.eventType:
            case SDKLogEventType.DEVICE_STATE:
                fields |= {
                    "task_type": event.taskType,
                    "low_power": event.isLowPowerMode,
                    "thermal_state": event.thermalState,
                }
            case SDKLogEventType.HISTORICAL_SYNC_START:
                populated = [count for count in event.dataTypeCounts if count.count > 0]
                fields |= {
                    "types_declared": len(populated),
                    "samples_expected": sum(count.count for count in populated),
                }
            case SDKLogEventType.HISTORICAL_TYPE_SYNC_END if flatten_outcome:
                # Sleep and workout identifiers have no series type, so they keep the native one.
                series_type = get_series_type_from_metric_type(event.dataType)
                fields |= {
                    "data_type": series_type.value if series_type else event.dataType,
                    "native_data_type": event.dataType,
                    "success": event.success,
                    "record_count": event.recordCount,
                }
            case SDKLogEventType.DELETIONS_NOT_FOUND:
                series_type = get_series_type_from_metric_type(event.dataType)
                fields["deletions_not_found"] = fields.get("deletions_not_found", 0) + event.count
                fields["deletions_not_found_types"] = sorted(
                    {*fields.get("deletions_not_found_types", []), series_type.value if series_type else event.dataType}
                )

    return {key: value for key, value in fields.items() if value is not None}


def _data_type_outcomes(body: SDKLogRequest) -> list[DataTypeOutcome]:
    """Per-type outcomes carried by this batch of log events.

    success=False means the export ended with that type still outstanding rather than a
    reported error, so it maps to UNFINISHED. A genuine failure carries an error code.

    recordCount is only kept for a type that finished. On an unfinished type the SDK sends
    the same running total for every type in the batch rather than that type's own count,
    so storing it would make each row claim the whole session's records.
    """
    outcomes = []
    for event in body.events:
        if event.eventType != SDKLogEventType.HISTORICAL_TYPE_SYNC_END:
            continue
        series_type = get_series_type_from_metric_type(event.dataType)
        match (event.success, bool(event.errorCode or event.errorMessage)):
            case (True, _):
                status = SyncStatus.SUCCESS
            case (_, True):
                status = SyncStatus.FAILED
            case _:
                status = SyncStatus.UNFINISHED
        outcomes.append(
            DataTypeOutcome(
                data_type=series_type.value if series_type else event.dataType,
                # The identifiers with no series type are events: sleep, workouts, symptoms and the like.
                kind=DataTypeKind.SERIES if series_type else DataTypeKind.EVENT,
                native_type=event.dataType,
                status=status,
                reported_records=event.recordCount if status == SyncStatus.SUCCESS else None,
                covered_start=event.timeRange.startDate if event.timeRange else None,
                covered_end=event.timeRange.endDate if event.timeRange else None,
                ended_at=event.timestamp,
                duration_ms=event.durationMs,
                error_code=event.errorCode,
                error=event.errorMessage,
            )
        )
    return outcomes


@router.post("/sdk/users/{user_id}/logs", status_code=status.HTTP_202_ACCEPTED)
def submit_sdk_logs(
    user_id: UUID,
    body: SDKLogRequest,
    auth: SDKAuthDep,
    request: Request,
) -> UploadDataResponse:
    """Accept SDK diagnostic log events and store to raw S3 storage.

    Used for observability into mobile SDK sync behavior (background task
    lifecycle, device state, sync success/failure).
    """
    if auth.auth_type == "sdk_token" and (not auth.user_id or str(auth.user_id) != str(user_id)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Token does not match user_id",
        )

    batch_id = str(uuid.uuid4())
    raw_provider = (body.provider or "").lower()
    # Canonical like the upload's, or the run would not be found under it ("google" vs "health_connect").
    provider = normalize_sdk_provider(raw_provider) or raw_provider or "unknown"
    event_types = [e.eventType for e in body.events]

    logger.info(
        "SDK log events received",
        action="sdk_logs_received",
        batch_id=batch_id,
        user_id=str(user_id),
        provider=provider,
        event_count=len(body.events),
        event_types=event_types,
        **sdk_request_metadata(request.headers, body.sdkVersion),
        **_event_fields(body),
    )

    if body.syncSessionId:
        run_key = f"sdk_{body.syncSessionId}"
        # The start event usually arrives before the first data batch, so it opens the run.
        if any(event.eventType == SDKLogEventType.HISTORICAL_SYNC_START for event in body.events):
            emit_sync_started(
                user_id,
                provider,
                SyncSource.SDK,
                scope=SyncScope.HISTORICAL,
                run_id=run_key,
                message=f"Historical {provider} export started",
                metadata={"sdk_version": body.sdkVersion, **_event_fields(body)},
            )
        try_record_data_types(run_key, _data_type_outcomes(body), scope=SyncScope.HISTORICAL)

    store_raw_payload(
        source="sdk_logs",
        provider=provider,
        payload=body.model_dump_json(),
        user_id=str(user_id),
        trace_id=batch_id,
    )

    return UploadDataResponse(
        status_code=202,
        response="Log events stored successfully",
        user_id=str(user_id),
    )
