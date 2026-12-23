"""The SDK record types stored as one event each, keyed by the record's id, and the category each goes to."""

from typing import Literal

from app.constants.series_types.sdk.health_events import SDK_TYPE_TO_HEALTH_EVENT_TYPE
from app.constants.series_types.sdk.reproductive_health import SDK_TYPE_TO_REPRODUCTIVE_HEALTH_TYPE
from app.constants.series_types.sdk.symptoms import SDK_TYPE_TO_SYMPTOM_TYPE
from app.schemas.enums import EventCategory

EntryCategory = Literal[EventCategory.REPRODUCTIVE_HEALTH, EventCategory.SYMPTOM, EventCategory.HEALTH_EVENT]

SDK_TYPE_TO_ENTRY_CATEGORY: dict[str, EntryCategory] = {
    **dict.fromkeys(SDK_TYPE_TO_REPRODUCTIVE_HEALTH_TYPE, EventCategory.REPRODUCTIVE_HEALTH),
    **dict.fromkeys(SDK_TYPE_TO_SYMPTOM_TYPE, EventCategory.SYMPTOM),
    **dict.fromkeys(SDK_TYPE_TO_HEALTH_EVENT_TYPE, EventCategory.HEALTH_EVENT),
}
