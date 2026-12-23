"""Health event records from the mobile SDKs, normalized to HealthEventDetailCreate."""

import re
from decimal import Decimal
from uuid import UUID

from app.constants.series_types.sdk.health_events import (
    SDK_AUDIO_EVENT_TYPES,
    SDK_AUDIO_LEVEL_KEY,
    SDK_AUDIO_LEVEL_UNIT,
    SDK_HEALTH_EVENT_THRESHOLD_KEYS,
    SDK_HEALTH_EVENT_VALUES,
)
from app.schemas.model_crud.activities import HealthEventDetailCreate
from app.schemas.providers.mobile_sdk.sync_request import MetricRecord

from .reproductive_health import normalized_value

# An HKQuantity as text, e.g. "120 count/min" or "90 dBASPL"; bounded by what the columns hold
_QUANTITY = re.compile(r"([0-9]{1,6}(?:\.[0-9]+)?)(?:\s+([\w/%·.()*^-]{1,32}))?")


def _metadata_quantity(record: MetricRecord, key: str | None) -> tuple[Decimal | None, str | None]:
    """The number and unit under a metadata key; (None, None) when missing or unreadable."""
    if key is None or not isinstance(record.metadata, dict):
        return None, None
    match = _QUANTITY.fullmatch(str(record.metadata.get(key)).strip())
    return (Decimal(match[1]), match[2]) if match else (None, None)


def _audio_level_db(record: MetricRecord) -> Decimal | None:
    """The sound level of an audio event; None when missing, unreadable or in another unit."""
    if record.type not in SDK_AUDIO_EVENT_TYPES:
        return None
    level, unit = _metadata_quantity(record, SDK_AUDIO_LEVEL_KEY)
    return level if unit in (None, SDK_AUDIO_LEVEL_UNIT) else None


def health_event_detail(record: MetricRecord, record_id: UUID) -> HealthEventDetailCreate:
    """The detail of one health event record."""
    threshold, threshold_unit = _metadata_quantity(record, SDK_HEALTH_EVENT_THRESHOLD_KEYS.get(record.type or ""))
    return HealthEventDetailCreate(
        record_id=record_id,
        value=normalized_value(record, SDK_HEALTH_EVENT_VALUES),
        threshold=threshold,
        threshold_unit=threshold_unit,
        audio_level_db=_audio_level_db(record),
    )
