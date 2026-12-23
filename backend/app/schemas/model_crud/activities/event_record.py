from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal, TypedDict
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.constants.devices_map import normalize_device_model
from app.schemas.enums import (
    DeviceType,
    EntrySource,
    EventCategory,
    HealthEventType,
    ReproductiveHealthType,
    SeriesType,
    SymptomType,
    WorkoutIntensity,
    WorkoutType,
)
from app.utils.dates import ZoneOffset
from app.utils.pagination import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE

from .source_filters import SourceFilterParams


class WorkoutInclude(StrEnum):
    """Optional expansions for workout read models, requested via the `include` query parameter."""

    ZONES = "zones"
    SEGMENTS = "segments"


class SleepInclude(StrEnum):
    """Optional expansions for sleep read models, requested via the `include` query parameter."""

    STAGES = "stages"


class EventRecordMetrics(TypedDict, total=False):
    """Optional workout or sleep metrics collected from providers."""

    heart_rate_min: int | None
    heart_rate_max: int | None
    heart_rate_avg: Decimal | None
    steps_count: int | None
    energy_burned: Decimal | None
    energy_series: SeriesType | None
    distance: Decimal | None
    max_speed: Decimal | None
    max_watts: Decimal | None
    moving_time_seconds: int | None
    total_elevation_gain: Decimal | None
    average_speed: Decimal | None
    average_cadence: Decimal | None
    average_watts: Decimal | None
    elev_high: Decimal | None
    elev_low: Decimal | None
    sleep_total_duration_minutes: int | None
    sleep_time_in_bed_minutes: int | None
    sleep_efficiency_score: Decimal | None
    sleep_deep_minutes: int | None
    sleep_rem_minutes: int | None
    sleep_light_minutes: int | None
    sleep_awake_minutes: int | None

    entry_source: EntrySource | None
    intensity: WorkoutIntensity | None
    label: str | None


class EventRecordBase(BaseModel):
    """Base schema for event record."""

    category: EventCategory = Field(EventCategory.WORKOUT, description="High-level category such as workout or sleep")
    type: str | None = Field(None, description="Provider-specific subtype, e.g. running")

    source_name: str = Field(description="Source/app name")
    device_model: str | None = Field(
        None,
        description="Device model/name for data source tracking",
    )

    duration_seconds: int | None = None
    start_datetime: datetime
    end_datetime: datetime
    zone_offset: ZoneOffset = None

    _normalize_device_model = field_validator("device_model")(normalize_device_model)


class EventRecordCreate(EventRecordBase):
    id: UUID
    external_id: str | None = None
    source: str | None = None
    user_id: UUID
    provider: str | None = None
    user_connection_id: UUID | None = None
    data_source_id: UUID | None = None
    software_version: str | None = None
    device_type: DeviceType | None = None
    device_id: str | None = None
    source_app_id: str | None = None
    device_manufacturer: str | None = None


class EventRecordUpdate(EventRecordBase):
    """Schema for updating an event record."""


class EventRecordResponse(EventRecordBase):
    """Schema returned to API consumers."""

    id: UUID
    external_id: str | None
    user_id: UUID | None
    source: str | None
    data_source_id: UUID | None


class EventRecordQueryParams(SourceFilterParams):
    """Filtering and sorting parameters for event records."""

    # Pagination
    cursor: str | None = Field(None, description="Pagination cursor")
    limit: int = Field(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE, description="Maximum number of records to return")
    offset: int = Field(0, ge=0, description="Number of results to skip (for non-cursor pagination)")

    # Date filtering
    start_datetime: datetime | None = Field(None, description="Start datetime for filtering records")
    end_datetime: datetime | None = Field(None, description="End datetime for filtering records")
    overlapping: bool = Field(
        False,
        description="Match records that overlap the range rather than lie inside it, for records that span days",
    )

    # Category and type filtering
    category: EventCategory | None = Field(
        EventCategory.WORKOUT,
        description="Record category (workout, sleep, etc). Defaults to workout.",
    )
    record_type: str | None = Field(
        None, description="Subtype filter, substring match (e.g. HKWorkoutActivityTypeRunning)"
    )
    workout_type: WorkoutType | None = Field(None, description="Exact normalized workout type filter")
    entry_type: ReproductiveHealthType | SymptomType | HealthEventType | None = Field(
        None, description="Exact type filter of reproductive health entries, symptoms and health events"
    )

    # Source filtering (provider, source, device_model, data_source_id come from SourceFilterParams)
    source_name: str | None = Field(None, description="Filter by source/app name")

    # Sleep filtering
    is_nap: bool | None = Field(None, description="Sleep only: true for naps, false for main sleep, None for both")

    # Duration filtering
    min_duration: int | None = Field(None, description="Minimum duration in seconds")
    max_duration: int | None = Field(None, description="Maximum duration in seconds")

    # Sorting
    sort_by: Literal[
        "start_datetime",
        "end_datetime",
        "duration_seconds",
        "type",
        "source_name",
    ] = Field("start_datetime", description="Sort field")
    sort_order: Literal["asc", "desc"] = Field("desc", description="Sort order")
