"""Per SDK provider, the device's own type names behind each canonical data type, for sync status."""

from collections import defaultdict
from collections.abc import Mapping
from enum import Enum
from typing import Any

from app.constants.series_types.sdk.metric_types import (
    ANDROID_METRIC_TYPE_TO_SERIES_TYPE,
    APPLE_METRIC_TYPE_TO_SERIES_TYPE,
    SAMSUNG_METRIC_TYPE_TO_SERIES_TYPE,
)
from app.constants.series_types.sdk.reproductive_health import SDK_TYPE_TO_REPRODUCTIVE_HEALTH_TYPE
from app.schemas.enums import EventCategory, ProviderName

_HEALTHKIT_REPRODUCTIVE = {
    t: EventCategory.REPRODUCTIVE_HEALTH for t in SDK_TYPE_TO_REPRODUCTIVE_HEALTH_TYPE if t.startswith("HK")
}
_HEALTH_CONNECT_REPRODUCTIVE = {
    t: EventCategory.REPRODUCTIVE_HEALTH for t in SDK_TYPE_TO_REPRODUCTIVE_HEALTH_TYPE if not t.startswith("HK")
}
_HEALTHKIT_EVENTS = {
    "HKCategoryTypeIdentifierSleepAnalysis": EventCategory.SLEEP,
    "HKWorkoutTypeIdentifier": EventCategory.WORKOUT,
    "HKCorrelationTypeIdentifierFood": EventCategory.MEAL,
}
_ANDROID_EVENTS = {"SLEEP": EventCategory.SLEEP, "WORKOUT": EventCategory.WORKOUT, "FOOD": EventCategory.MEAL}


def _by_data_type(*maps: Mapping[Any, Enum]) -> dict[str, list[str]]:
    sdk_types: dict[str, list[str]] = defaultdict(list)
    for sdk_type, data_type in (pair for m in maps for pair in m.items()):
        sdk_types[data_type.value].append(str(sdk_type))
    return {data_type: sorted(names) for data_type, names in sdk_types.items()}


SDK_TYPES_BY_PROVIDER: dict[str, dict[str, list[str]]] = {
    ProviderName.APPLE: _by_data_type(APPLE_METRIC_TYPE_TO_SERIES_TYPE, _HEALTHKIT_EVENTS, _HEALTHKIT_REPRODUCTIVE),
    ProviderName.HEALTH_CONNECT: _by_data_type(
        ANDROID_METRIC_TYPE_TO_SERIES_TYPE, _ANDROID_EVENTS, _HEALTH_CONNECT_REPRODUCTIVE
    ),
    # Samsung Health has no reproductive health types.
    ProviderName.SAMSUNG: _by_data_type(SAMSUNG_METRIC_TYPE_TO_SERIES_TYPE, _ANDROID_EVENTS),
}


def sdk_types_for(provider: str, data_type: str) -> list[str]:
    """The provider's own type names whose data lands in this canonical type; empty when none."""
    return SDK_TYPES_BY_PROVIDER.get(provider, {}).get(data_type, [])
