from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.enums import (
    HEALTH_EVENT_VALUE_ENUMS,
    REPRODUCTIVE_HEALTH_VALUE_ENUMS,
    SYMPTOM_VALUE_ENUMS,
    CervicalMucusSensation,
    EntrySource,
    HealthEventType,
    ReproductiveHealthType,
    SymptomSeverity,
    SymptomType,
    WorkoutIntensity,
)
from app.schemas.model_crud.activities import SleepStage
from app.schemas.model_crud.activities.zones import HRZones, PowerZones
from app.schemas.utils import SourceMetadata

from .summaries import SleepStagesSummary


class WorkoutTotals(BaseModel):
    """Workouts matching a filter, added up in the database rather than paged."""

    count: int = Field(..., description="Workouts that match the filters", example=42)
    duration_seconds: int = Field(..., description="Sum of their durations", example=95400)
    calories_kcal: float | None = Field(
        None, description="Sum of reported energy burned; null when none reported any", example=18250.5
    )
    distance_meters: float | None = Field(
        None, description="Sum of reported distance; null when none reported any", example=212400.0
    )


class Workout(BaseModel):
    id: UUID
    type: str  # Should be WorkoutType enum ideally
    name: str | None = Field(None, example="Morning Run")
    start_time: datetime
    end_time: datetime
    zone_offset: str | None = None
    duration_seconds: int | None = None
    source: SourceMetadata
    entry_source: EntrySource | None = Field(
        None,
        description="How the workout was recorded, normalized across providers.",
        examples=["automatic"],
    )
    intensity: WorkoutIntensity | None = Field(
        None,
        description="Subjective intensity of the workout, normalized across providers.",
        examples=["moderate"],
    )
    calories_kcal: float | None = None
    distance_meters: float | None = None
    avg_heart_rate_bpm: int | None = None
    max_heart_rate_bpm: int | None = None
    avg_pace_sec_per_km: int | float | None = None
    elevation_gain_meters: float | None = None
    heart_rate_min: int | None = None
    steps_count: int | None = None
    average_speed: float | None = None
    max_speed: float | None = None
    average_cadence: float | None = None
    average_watts: float | None = None
    max_watts: float | None = None
    average_met: float | None = Field(
        None, description="The workout's average metabolic equivalent (MET), from its physical_effort series."
    )
    moving_time_seconds: int | None = None
    elev_high: float | None = None
    elev_low: float | None = None
    hr_zones: HRZones | None = None
    power_zones: PowerZones | None = None
    segments: list[dict] | None = None


class Macros(BaseModel):
    protein_g: float | None = None
    carbohydrates_g: float | None = None
    fat_g: float | None = None
    fiber_g: float | None = None


class NutrientValue(BaseModel):
    value: float
    unit: str


class Meal(BaseModel):
    id: UUID
    timestamp: datetime
    meal_type: str | None = None
    name: str | None = None
    source: SourceMetadata
    calories_kcal: float | None = None
    macros: Macros | None = None
    water_ml: float | None = None
    nutrients: dict[str, NutrientValue] = Field(
        default_factory=dict,
        description="All nutrient values recorded for the meal, keyed by series type (e.g. dietary_sugar)",
        example={"dietary_sugar": {"value": 12.5, "unit": "g"}},
    )


def _values(enum: type[StrEnum]) -> str:
    return ", ".join(member.value for member in enum)


def _values_by_type(enums: Mapping[Any, type[StrEnum]]) -> str:
    return "; ".join(f"`{t}`: {_values(enum)}" for t, enum in enums.items())


_REPRODUCTIVE_HEALTH_VALUE_DOC = (
    f"Normalized value, by `type`: {_values_by_type(REPRODUCTIVE_HEALTH_VALUE_ENUMS)}"
    ". Null for the other types, where the entry itself is the signal."
)
_SYMPTOM_VALUE_DOC = (
    f"How strong the symptom was: {_values(SymptomSeverity)}. Other values for {_values_by_type(SYMPTOM_VALUE_ENUMS)}. "
    "`not_present` means the user logged that they do not have the symptom: do not count it as an occurrence. "
    "Null when the phone sent a value Open Wearables does not know."
)
_HEALTH_EVENT_VALUE_DOC = (
    f"Normalized value, by `type`: {_values_by_type(HEALTH_EVENT_VALUE_ENUMS)}"
    ". Null for the other types, where the event itself is the signal."
)


class ReproductiveHealthRecord(BaseModel):
    """One reproductive health entry, as the phone's health store recorded it."""

    id: UUID
    type: ReproductiveHealthType = Field(..., description="What the entry records", example="menstrual_flow")
    start_time: datetime
    end_time: datetime | None = Field(
        ..., description="Equal to `start_time` for an entry at a single moment; null while ongoing"
    )
    zone_offset: str | None = None
    source: SourceMetadata
    value: str | None = Field(None, description=_REPRODUCTIVE_HEALTH_VALUE_DOC, example="light")
    cycle_start: bool | None = Field(
        None, description="`menstrual_flow` only: whether this is the first day of a period (HealthKit only)"
    )
    protection_used: bool | None = Field(
        None, description="`sexual_activity` only: whether protection was used; null when not recorded"
    )
    cervical_mucus_sensation: str | None = Field(
        None, description=f"`cervical_mucus` only: {_values(CervicalMucusSensation)} (Health Connect only)"
    )


class SymptomRecord(BaseModel):
    """One symptom entry, as the user logged it in Apple Health."""

    id: UUID
    type: SymptomType = Field(..., description="The symptom", example="headache")
    start_time: datetime
    end_time: datetime | None = Field(
        ..., description="Equal to `start_time` for an entry at a single moment; null while ongoing"
    )
    zone_offset: str | None = None
    source: SourceMetadata
    value: str | None = Field(None, description=_SYMPTOM_VALUE_DOC, example="moderate")


class HealthEventRecord(BaseModel):
    """One health event from Apple Health: an alert, a stand hour, a mindful session, ..."""

    id: UUID
    type: HealthEventType = Field(..., description="What happened", example="high_heart_rate_event")
    start_time: datetime
    end_time: datetime | None = Field(
        ..., description="Equal to `start_time` for an event at a single moment; null while ongoing"
    )
    zone_offset: str | None = None
    source: SourceMetadata
    value: str | None = Field(None, description=_HEALTH_EVENT_VALUE_DOC, example=None)
    threshold: float | None = Field(
        None,
        description="Heart rate and cardio fitness alerts: the threshold that triggered it; null when not sent",
        example=120.0,
    )
    threshold_unit: str | None = Field(
        None, description="Unit of `threshold`, as HealthKit names it", example="count/min"
    )
    audio_level_db: float | None = Field(
        None,
        description="Audio exposure events: the sound level measured, in dBASPL (not the limit); null when not sent",
        example=None,
    )


class Measurement(BaseModel):
    id: UUID
    type: Literal["weight", "blood_pressure", "body_composition", "temperature", "blood_glucose"]
    timestamp: datetime
    source: SourceMetadata
    values: dict[str, float | str] = Field(..., description="Measurement-specific values", example={"weight_kg": 72.5})


class SleepTotals(BaseModel):
    """Sleep sessions matching a filter, added up in the database rather than paged."""

    count: int = Field(..., description="Sessions that match the filters, naps included", example=30)
    naps: int = Field(..., description="Of those, how many are naps", example=4)
    sleep_duration_seconds: int = Field(..., description="Sum of time asleep", example=799200)
    time_in_bed_seconds: int = Field(
        ..., description="Sum of time in bed, or of the session's span where none was reported", example=871200
    )
    avg_efficiency_percent: float | None = Field(
        None, description="Mean efficiency over the sessions that report one", example=91.4
    )


class SleepSession(BaseModel):
    id: UUID
    start_time: datetime
    end_time: datetime
    zone_offset: str | None = None
    source: SourceMetadata
    duration_seconds: int = Field(
        ...,
        description=(
            "Time from start_time to end_time, awake time included; for a night merged from several "
            "sessions, the gaps between them too"
        ),
        example=28800,
    )
    sleep_duration_seconds: int | None = Field(
        None, description="Time asleep, awake time excluded; whole minutes, so a multiple of 60", example=25800
    )
    time_in_bed_seconds: int | None = Field(
        None, description="Time in bed, awake time included; whole minutes, so a multiple of 60", example=28200
    )
    efficiency_percent: float | None = None
    stages: SleepStagesSummary | None = None
    sleep_stage_intervals: list[SleepStage] | None = None
    is_nap: bool = Field(
        False,
        description=(
            "Whether the session is a nap: from the provider when it flags naps, else derived by Open Wearables "
            "(see Data types)"
        ),
    )
    is_final: bool = Field(
        ...,
        description="Whether no more data is expected for this session; until then the provider may still extend it",
        example=True,
    )


class MenstrualCycleRecord(BaseModel):
    id: UUID
    start_time: datetime
    end_time: datetime
    zone_offset: str | None = None
    source: SourceMetadata
    current_phase: int | None = None
    current_phase_type: str | None = None
    day_in_cycle: int | None = None
    cycle_length: int | None = None
    predicted_cycle_length: int | None = None
    is_predicted_cycle: bool | None = None
    period_length: int | None = None
    length_of_current_phase: int | None = None
    days_until_next_phase: int | None = None
    fertile_window_start: int | None = None
    length_of_fertile_window: int | None = None
    last_updated_at: datetime | None = None
    has_specified_cycle_length: bool | None = None
    has_specified_period_length: bool | None = None
    pregnancy_snapshot: list[dict] | None = None
