# ruff: noqa: N815

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.constants.series_types.sdk import (
    INTERVAL_MINUTE_METRIC_TYPES,
    SDKMetricType,
    SleepPhase,
    WorkoutStatisticType,
)
from app.constants.workout_types import SDKWorkoutType
from app.schemas.sync_status import SyncScope


class DeviceType(StrEnum):
    """Device type for HealthKit records."""

    PHONE = "phone"
    WATCH = "watch"
    SCALE = "scale"
    RING = "ring"
    FITNESS_BAND = "fitness_band"
    CHEST_STRAP = "chest_strap"
    HEAD_MOUNTED = "head_mounted"
    SMART_DISPLAY = "smart_display"
    UNKNOWN = "unknown"


class RecordingMethod(StrEnum):
    """Recording method for HealthKit records."""

    ACTIVE = "active"
    AUTOMATIC = "automatic"
    MANUAL = "manual"
    UNKNOWN = "unknown"


class OSVersion(BaseModel):
    """Operating system version info from HealthKit source."""

    model_config = ConfigDict(populate_by_name=True)

    major_version: int = Field(alias="majorVersion")
    minor_version: int = Field(alias="minorVersion")
    patch_version: int = Field(alias="patchVersion")


class SourceInfo(BaseModel):
    """Source/device information for HealthKit records."""

    model_config = ConfigDict(populate_by_name=True)

    app_id: str | None = Field(default=None, alias="appId")
    name: str | None = None
    bundle_identifier: str | None = Field(default=None, alias="bundleIdentifier")
    version: str | None = None
    product_type: str | None = Field(default=None, alias="productType")
    operating_system_version: OSVersion | None = Field(default=None, alias="operatingSystemVersion")
    device_id: str | None = Field(default=None, alias="deviceId")
    device_name: str | None = Field(default=None, alias="deviceName")
    device_manufacturer: str | None = Field(default=None, alias="deviceManufacturer")
    device_type: DeviceType | str | None = Field(default=None, alias="deviceType")
    device_model: str | None = Field(default=None, alias="deviceModel")
    device_hardware_version: str | None = Field(default=None, alias="deviceHardwareVersion")
    device_software_version: str | None = Field(default=None, alias="deviceSoftwareVersion")
    recording_method: RecordingMethod | str | None = Field(default=None, alias="recordingMethod")


class MetricRecord(BaseModel):
    """Health metric record from HealthKit (heart rate, steps, distance, etc.)."""

    id: str | None = None
    parentId: str | None = None
    type: SDKMetricType | str | None = None
    startDate: datetime
    endDate: datetime
    zoneOffset: str | None = None
    source: SourceInfo | None = None
    value: Decimal = Field(
        description="Ignored for ACTIVITY_INTENSITY_MODERATE and ACTIVITY_INTENSITY_VIGOROUS: "
        "their minutes are computed from startDate and endDate."
    )
    unit: str | None = Field(
        description="Ignored for ACTIVITY_INTENSITY_MODERATE and ACTIVITY_INTENSITY_VIGOROUS: "
        "their minutes are computed from startDate and endDate."
    )
    count: int | None = Field(
        None,
        description=(
            "HKQuantitySample.count. Above 1 for a quantity series, e.g. one HealthKit condensed from older samples."
        ),
    )
    metadata: list[dict[str, Any]] | dict[str, Any] | None = None

    @model_validator(mode="after")
    def _interval_holds_minutes(self) -> MetricRecord:
        if self.type in INTERVAL_MINUTE_METRIC_TYPES and self.endDate <= self.startDate:
            raise ValueError("endDate must be after startDate for a record whose minutes are its length")
        return self


class SleepRecord(BaseModel):
    """Sleep analysis record from HealthKit."""

    id: str | None = None
    parentId: str | None = None
    stage: SleepPhase | str
    startDate: datetime
    endDate: datetime
    zoneOffset: str | None = None
    source: SourceInfo | None = None
    values: list[dict[str, Any]] | None = None
    metadata: list[dict[str, Any]] | dict[str, Any] | None = None


class WorkoutStatistic(BaseModel):
    """Schema for workout statistic (distance, heart rate, calories, etc.)."""

    type: WorkoutStatisticType | str
    unit: str
    value: float | int


class WorkoutLap(BaseModel):
    """HealthKit workout event (lap, segment or marker) or Health Connect lap (no `type`)."""

    type: str | None = None
    startDate: datetime
    endDate: datetime
    duration: float | None = None
    distanceM: float | None = None
    strokeStyle: str | None = None  # freestyle | backstroke | breaststroke | butterfly | kickboard | mixed | unknown
    strokeCount: float | None = None
    swolf: float | None = None
    metadata: dict[str, Any] | None = None


class WorkoutSegment(BaseModel):
    """Exercise segment of a workout (Health Connect `ExerciseSegment`)."""

    type: str | None = None
    startDate: datetime
    endDate: datetime
    repetitions: int | None = None
    metadata: dict[str, Any] | None = None


class WorkoutRoutePoint(BaseModel):
    """One GPS location of a workout route. Other keys (accuracy, speed, course) are ignored."""

    # NaN / Infinity fail validation, so the point is dropped instead of stored.
    model_config = ConfigDict(allow_inf_nan=False)

    timestamp: datetime | None = None
    latitude: float | None = None
    longitude: float | None = None
    altitudeM: float | None = None


class WorkoutSample(BaseModel):
    """One per-sample measurement recorded during a workout (heart rate, speed, cadence, power)."""

    model_config = ConfigDict(allow_inf_nan=False)

    timestamp: datetime | None = None
    type: str | None = None
    value: float | None = None
    unit: str | None = None


_WORKOUT_ITEM_MODELS: dict[str | None, type[BaseModel]] = {
    "route": WorkoutRoutePoint,
    "samples": WorkoutSample,
    "segments": WorkoutSegment,
    "laps": WorkoutLap,
}


class Workout(BaseModel):
    """Schema for workout/exercise session from HealthKit."""

    id: str | None = None
    parentId: str | None = None
    type: SDKWorkoutType | str | None = None
    startDate: datetime
    endDate: datetime
    zoneOffset: str | None = None
    source: SourceInfo | None = None
    title: str | None = None
    notes: str | None = None
    values: list[WorkoutStatistic] | None = None
    route: list[WorkoutRoutePoint] | None = None
    samples: list[WorkoutSample] | None = None
    segments: list[WorkoutSegment] | None = None
    laps: list[WorkoutLap] | None = None

    @field_validator("route", "samples", "segments", "laps", mode="before")
    @classmethod
    def _drop_invalid_items(cls, items: Any, info: ValidationInfo) -> Any:
        """A malformed item is dropped on its own instead of failing the workout."""
        if not isinstance(items, list):
            return items
        model = _WORKOUT_ITEM_MODELS[info.field_name]
        valid = []
        for item in items:
            try:
                valid.append(model.model_validate(item))
            except ValidationError:
                continue
        return valid

    # everything below is unused for now
    metadata: list[dict[str, Any]] | dict[str, Any] | None = None


MAX_REPLACE_RANGE = timedelta(days=1)


class ReplaceRange(BaseModel):
    """A range of one type whose stored samples the batch replaces, sent for a day the device deleted from."""

    type: str
    start: AwareDatetime
    end: AwareDatetime

    @model_validator(mode="after")
    def _bounded(self) -> ReplaceRange:
        if not self.start < self.end <= self.start + MAX_REPLACE_RANGE:
            raise ValueError("end must be after start and at most one day later")
        return self


class DeletedRecord(BaseModel):
    """A sample the device's health store no longer holds (a HealthKit HKDeletedObject)."""

    id: str = Field(min_length=1, max_length=100)
    type: str


class SyncRequestData(BaseModel):
    """Inner data structure for Apple HealthKit sync request.

    Contains the actual health data arrays.
    """

    records: list[MetricRecord] = Field(
        default_factory=list,
        description="Time-series health measurements (heart rate, steps, distance, etc.)",
    )
    sleep: list[SleepRecord] = Field(
        default_factory=list,
        description="Sleep phase records (in bed, awake, light, deep, REM).",
    )
    workouts: list[Workout] = Field(
        default_factory=list,
        description="Exercise/workout sessions with optional statistics (distance, heart rate, calories, etc.)",
    )
    replaceRanges: list[ReplaceRange] = Field(
        default_factory=list,
        description=(
            "Ranges of one record type whose stored samples are deleted before this batch is written, so the batch "
            "replaces them. Sent with every sample of the range the device still holds. Ignored for food, water, "
            "series several record types share, and a type the batch lost a record of to validation."
        ),
    )
    deletions: list[DeletedRecord] = Field(
        default_factory=list,
        description=(
            "Samples deleted on the device since the last sync, by id and record type. Only food and water items "
            "(dietary types and water) are removed; deletions of other types are ignored."
        ),
    )


class SyncRequest(BaseModel):
    """Schema for Apple HealthKit data import via SDK.

    This schema represents the structure of health data exported from Apple HealthKit
    and sent to the SDK sync endpoint. The data is processed asynchronously via Celery.

    Structure:
    - `data.records`: Time-series measurements (heart rate, steps, distance, etc.)
    - `data.sleep`: Sleep phase records (in bed, awake, light, deep, REM)
    - `data.workouts`: Exercise/workout sessions with statistics

    All fields within `data` are optional - you can send any combination of records, sleep, and workouts.
    """

    provider: str
    sdkVersion: str
    syncTimestamp: datetime
    syncSessionId: str | None = Field(
        None,
        description=(
            "Device-generated id, stable for one historical export and shared by every "
            "batch it produces. Absent on SDK versions that do not send it yet."
        ),
    )
    syncType: SyncScope | None = Field(
        None,
        description="Whether this batch belongs to a historical export or to live sync.",
    )
    data: SyncRequestData = Field(
        default_factory=SyncRequestData,
        description="Container for health data arrays (records, sleep, workouts)",
    )

    class Config:
        json_schema_extra = {
            "example": {
                "provider": "samsung",
                "sdkVersion": "0.1.0",
                "syncTimestamp": "2026-02-24T10:00:00Z",
                "data": {
                    "records": [
                        {
                            "id": "abc-xyz-123-sys",
                            "type": "BLOOD_PRESSURE_SYSTOLIC",
                            "startDate": "2026-02-24T08:30:00Z",
                            "endDate": "2026-02-24T08:30:00Z",
                            "zoneOffset": "+01:00",
                            "source": {
                                "appId": "com.sec.android.app.shealth",
                                "deviceId": "R9ZW30ABC12",
                                "deviceName": "Galaxy Watch7",
                                "deviceManufacturer": "Samsung",
                                "deviceModel": "SM-R960",
                                "deviceType": "watch",
                                "recordingMethod": None,  # null
                            },
                            "value": 122.0,
                            "unit": "mmHg",
                            "parentId": "abc-xyz-123",
                            "metadata": None,  # null
                        }
                    ],
                    "sleep": [
                        {
                            "id": "slp-001-s0-0",
                            "parentId": "slp-001",
                            "stage": "light",
                            "startDate": "2026-02-23T23:10:00Z",
                            "endDate": "2026-02-24T00:00:00Z",
                            "zoneOffset": "+01:00",
                            "source": {
                                "appId": "com.sec.android.app.shealth",
                                "deviceId": "R9ZW30ABC12",
                                "deviceName": "Galaxy Watch7",
                                "deviceManufacturer": "Samsung",
                                "deviceModel": "SM-R960",
                                "deviceType": "watch",
                                "recordingMethod": None,  # null
                            },
                            "values": [{"type": "sleepScore", "value": 82, "unit": "score"}],
                            "metadata": None,  # null
                        }
                    ],
                    "workouts": [
                        {
                            "id": "wrk-001-s0",
                            "parentId": "wrk-001",
                            "type": "RUNNING",
                            "startDate": "2026-02-24T06:00:00Z",
                            "endDate": "2026-02-24T06:45:00Z",
                            "zoneOffset": "+01:00",
                            "source": {
                                "appId": "com.sec.android.app.shealth",
                                "deviceId": "R9ZW30ABC12",
                                "deviceName": "Galaxy Watch7",
                                "deviceManufacturer": "Samsung",
                                "deviceModel": "SM-R960",
                                "deviceType": "watch",
                                "recordingMethod": None,  # null
                            },
                            "title": None,  # null
                            "notes": "Morning run in the park",
                            "values": [
                                {"type": "duration", "value": 2700000, "unit": "ms"},
                                {"type": "calories", "value": 345.5, "unit": "kcal"},
                                {"type": "distance", "value": 5234.0, "unit": "m"},
                                {"type": "meanHeartRate", "value": 142.3, "unit": "bpm"},
                                {"type": "maxHeartRate", "value": 178.0, "unit": "bpm"},
                                {"type": "minHeartRate", "value": 95.0, "unit": "bpm"},
                                {"type": "meanSpeed", "value": 1.50, "unit": "m/s"},
                                {"type": "maxSpeed", "value": 3.20, "unit": "m/s"},
                                {"type": "meanCadence", "value": 165.0, "unit": "spm"},
                                {"type": "maxCadence", "value": 182.0, "unit": "spm"},
                                {"type": "altitudeGain", "value": 45.0, "unit": "m"},
                                {"type": "altitudeLoss", "value": 42.0, "unit": "m"},
                                {"type": "maxAltitude", "value": 185.0, "unit": "m"},
                                {"type": "minAltitude", "value": 140.0, "unit": "m"},
                                {"type": "vo2Max", "value": 42.5, "unit": "mL/kg/min"},
                            ],
                            "segments": None,  # null
                            "laps": None,  # null
                            "route": [
                                {
                                    "timestamp": "2026-02-24T06:01:00Z",
                                    "latitude": 52.229676,
                                    "longitude": 21.012229,
                                    "altitudeM": 142.0,
                                    "horizontalAccuracyM": 3.5,
                                    "verticalAccuracyM": None,  # null
                                }
                            ],
                            "samples": [
                                {
                                    "timestamp": "2026-02-24T06:01:00Z",
                                    "type": "heartRate",
                                    "value": 110.0,
                                    "unit": "bpm",
                                },
                                {"timestamp": "2026-02-24T06:01:00Z", "type": "cadence", "value": 155.0, "unit": "spm"},
                                {"timestamp": "2026-02-24T06:01:00Z", "type": "speed", "value": 1.8, "unit": "m/s"},
                            ],
                            "metadata": None,  # null
                        }
                    ],
                },
            }
        }
