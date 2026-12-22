"""Optional raw payload storage for debugging incoming data.

Stores raw payloads received from SDKs, webhooks, and API responses.
Disabled by default - enable via RAW_PAYLOAD_STORAGE env var.

Supported backends:
    - "disabled" (default): no-op
    - "log": prints JSON to stdout
    - "s3": uploads to S3 bucket (configured via RAW_PAYLOAD_S3_BUCKET / AWS creds)

Usage (one-liner at ingestion point):
    store_raw_payload(source="webhook", provider="garmin", payload=data)
"""

import json
import sys
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import sentry_sdk

from app.services.s3_client import create_s3_client
from app.utils.exceptions import ConfigurationError
from app.utils.structured_logging import get_logger, json_serial

logger = get_logger(__name__)

_storage_backend: str = "disabled"
_max_size_bytes: int = 10 * 1024 * 1024  # 10 MB
_s3_bucket: str | None = None
_s3_prefix: str = "raw-payloads"
_s3_client: Any = None
_fit_files_enabled: bool = False


def configure(
    storage_backend: str,
    max_size_bytes: int,
    s3_bucket: str | None = None,
    s3_prefix: str = "raw-payloads",
    s3_endpoint_url: str | None = None,
    fit_files_enabled: bool = False,
    transport_enabled: bool = False,
) -> None:
    """Called once at startup from settings."""
    global _storage_backend, _max_size_bytes, _s3_bucket, _s3_prefix, _s3_client, _fit_files_enabled
    _storage_backend = storage_backend
    _max_size_bytes = max_size_bytes
    _s3_prefix = s3_prefix
    _fit_files_enabled = False

    if storage_backend == "s3" or fit_files_enabled or transport_enabled:
        _s3_bucket = s3_bucket
        if not _s3_bucket:
            logger.error("S3 storage requested but no S3 bucket configured", alert=True)
            _storage_backend = "disabled"
            return
        _s3_client = _create_s3_client(endpoint_url=s3_endpoint_url)
        if _s3_client is None:
            logger.error("Failed to create S3 client - raw payload storage disabled", alert=True)
            _storage_backend = "disabled"
            return
        if storage_backend != "s3":
            # Client created solely for FIT file storage / payload transport
            _storage_backend = "disabled"
        _fit_files_enabled = fit_files_enabled


def _create_s3_client(endpoint_url: str | None = None) -> Any:
    """Create a boto3 S3 client using app AWS settings (shared factory)."""
    return create_s3_client(endpoint_url)


def store_raw_payload(
    *,
    source: str,
    provider: str,
    payload: Any,
    user_id: str | None = None,
    trace_id: str | None = None,
) -> str | None:
    """Store a raw payload for debugging. No-op when disabled.

    Args:
        source: Origin type - "sdk", "webhook", or "api_response"
        provider: Provider name (e.g. "garmin", "apple", "strava")
        payload: Raw data (dict, list, or pre-serialized string)
        user_id: Optional user identifier for correlation
        trace_id: Optional trace/batch ID for correlation with processed data

    Returns:
        The ``s3://bucket/key`` reference when the payload went to S3, else None.
    """
    if _storage_backend == "disabled":
        return None

    payload_str = payload if isinstance(payload, str) else json.dumps(payload, default=json_serial)

    # Skip payloads that exceed size limit
    size = len(payload_str.encode("utf-8"))
    if size > _max_size_bytes:
        logger.warning(
            "Raw payload skipped (size exceeds limit)",
            provider=provider,
            source=source,
            size_bytes=size,
            max_size_bytes=_max_size_bytes,
        )
        return None

    ref = None
    if _storage_backend == "log":
        _store_to_log(source, provider, payload_str, size, user_id, trace_id)
    elif _storage_backend == "s3":
        ref = put_payload_to_s3(
            source=source, provider=provider, payload=payload_str, user_id=user_id, trace_id=trace_id
        )

    if _storage_backend == "s3" and ref is None:
        return None  # upload failed - there is nothing to point at

    # Point any Sentry error later in this request/task at the stored payload - the
    # reference only, never the content.
    sentry_sdk.add_breadcrumb(
        category="raw_payload",
        message=f"Raw payload stored ({_storage_backend})",
        data={"ref": ref, "source": source, "provider": provider, "trace_id": trace_id, "size_bytes": size},
    )
    return ref


def get_payload_from_s3(ref: str) -> str:
    """Read a payload back from an ``s3://bucket/key`` reference.

    Raises on any read failure; the caller decides whether to retry the task.
    """
    if _s3_client is None:
        raise ConfigurationError("Cannot get payload: S3 client not configured")
    bucket, key = _split_ref(ref)
    obj = _s3_client.get_object(Bucket=bucket, Key=key)
    return obj["Body"].read().decode("utf-8")


def delete_payload_from_s3(ref: str) -> None:
    """Delete a payload by ``s3://bucket/key`` reference. Best-effort - never raises.

    Drops a transport-only copy once the data is persisted, so a deployment that opted out
    of payload archival does not accumulate them. Needs ``s3:DeleteObject``.
    """
    if _s3_client is None:
        return
    try:
        bucket, key = _split_ref(ref)
        _s3_client.delete_object(Bucket=bucket, Key=key)
    except Exception as e:
        logger.error("Failed to delete payload from S3", exc_info=e, ref=ref)


def _split_ref(ref: str) -> tuple[str, str]:
    """Split ``s3://bucket/key``.

    The bucket travels in the reference because app/worker config drift would otherwise
    turn into a silent 404 on a payload that was written just fine.
    """
    if not ref.startswith("s3://"):
        # A bare key would split into a bucket named after our own prefix, reading from
        # someone else's bucket without a word of complaint.
        raise ValueError(f"Payload reference must be an s3:// URI: {ref}")
    bucket, _, key = ref[len("s3://") :].partition("/")
    if not bucket or not key:
        raise ValueError(f"Malformed S3 payload reference: {ref}")
    return bucket, key


def _store_to_log(
    source: str,
    provider: str,
    payload_str: str,
    size: int,
    user_id: str | None,
    trace_id: str | None,
) -> None:
    entry: dict[str, Any] = {
        "level": "debug",
        "message": "raw_payload",
        "source": source,
        "provider": provider,
        "size_bytes": size,
    }
    if user_id:
        entry["user_id"] = user_id
    if trace_id:
        entry["trace_id"] = trace_id
    entry["payload"] = payload_str

    print(json.dumps(entry), file=sys.stdout, flush=True)


def put_payload_to_s3(
    *,
    source: str,
    provider: str,
    payload: str,
    user_id: str | None = None,
    trace_id: str | None = None,
) -> str | None:
    """Upload a serialized payload to S3 and return its ``s3://bucket/key`` reference.

    Key format: {prefix}/{provider}/{source}/{YYYY-MM-DD}/{user_id}/{uuid}.json
    Metadata includes user_id, trace_id, and size for easy filtering.

    Returns None on failure - a caller that needs the reference has to handle that.
    """
    if _s3_client is None or _s3_bucket is None:
        logger.warning("S3 client or bucket not configured - skipping payload upload")
        return None

    body = payload.encode("utf-8")
    now = datetime.now(UTC)
    date_part = now.strftime("%Y-%m-%d")
    file_id = uuid4().hex[:12]
    user_part = user_id if user_id else "_unknown"
    key = f"{_s3_prefix}/{provider}/{source}/{date_part}/{user_part}/{file_id}.json"

    metadata: dict[str, str] = {
        "source": source,
        "provider": provider,
        "size_bytes": str(len(body)),
        "timestamp": now.isoformat(),
    }
    if user_id:
        metadata["user_id"] = user_id
    if trace_id:
        metadata["trace_id"] = trace_id

    try:
        _s3_client.put_object(
            Bucket=_s3_bucket,
            Key=key,
            Body=body,
            ContentType="application/json",
            Metadata=metadata,
        )
        logger.debug("Stored payload to S3", bucket=_s3_bucket, key=key, size_bytes=len(body))
        return f"s3://{_s3_bucket}/{key}"
    except Exception as e:
        logger.error("Failed to store payload to S3", exc_info=e, bucket=_s3_bucket, key=key)
        return None


def store_fit_file(
    *,
    provider: str,
    fit_bytes: bytes,
    user_id: str,
    activity_id: str,
) -> None:
    """Store a raw FIT file to S3. No-op when STORE_FIT_FILES is disabled.

    Key format: fit-files/{provider}/{YYYY-MM-DD}/{user_id}/{activity_id}.fit
    Uses the same S3 client and bucket as raw payload storage.
    """
    if not _fit_files_enabled:
        return
    if _s3_client is None or _s3_bucket is None:
        logger.warning("Cannot store FIT file — S3 not configured")
        return

    now = datetime.now(UTC)
    key = f"fit-files/{provider}/{now.strftime('%Y-%m-%d')}/{user_id}/{activity_id}.fit"
    metadata = {"provider": provider, "user_id": user_id, "activity_id": str(activity_id)}

    try:
        _s3_client.put_object(
            Bucket=_s3_bucket,
            Key=key,
            Body=fit_bytes,
            ContentType="application/octet-stream",
            Metadata=metadata,
        )
        logger.debug("Stored FIT file to S3", bucket=_s3_bucket, key=key, size_bytes=len(fit_bytes))
    except Exception:
        logger.error("Failed to store FIT file to S3", bucket=_s3_bucket, key=key)
