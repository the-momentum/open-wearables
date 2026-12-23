from app.constants.series_types.sdk.health_events import SDK_TYPE_TO_HEALTH_EVENT_TYPE
from app.constants.series_types.sdk.metric_types import APPLE_METRIC_TYPE_TO_SERIES_TYPE
from app.constants.series_types.sdk.reproductive_health import HEALTHKIT_REPRODUCTIVE_HEALTH_TYPES
from app.constants.series_types.sdk.symptoms import SDK_TYPE_TO_SYMPTOM_TYPE
from app.constants.series_types.sdk.workout_samples import WORKOUT_ROUTE_SERIES
from app.constants.series_types.sdk.workout_statistics import WORKOUT_STATISTIC_TYPE_TO_SERIES_TYPE
from app.schemas.enums import HealthEventType, SeriesType, SymptomType
from app.schemas.enums.health_score_category import HealthScoreCategory

# Apple HealthKit emits only HKQuantityTypeIdentifier... metrics (HRV as SDNN, plus RMSSD on iOS 27+).
TIMESERIES: frozenset[SeriesType] = frozenset(
    {
        *APPLE_METRIC_TYPE_TO_SERIES_TYPE.values(),
        *WORKOUT_STATISTIC_TYPE_TO_SERIES_TYPE.values(),
        *WORKOUT_ROUTE_SERIES,  # workouts[].route, gated by settings.ingest_workout_samples
    }
)

# EventRecordDetail fields populated by the shared SDK import service (workout records)
WORKOUT_FIELDS: frozenset[str] = frozenset(
    {
        "heart_rate_min",
        "heart_rate_max",
        "heart_rate_avg",
        "steps_count",
        "energy_burned",
        "distance",
        "max_speed",
        "average_speed",
        "average_cadence",
        "average_watts",
        "total_elevation_gain",
        "elev_high",
        "elev_low",
        "entry_source",
        "segments",
    }
)

# EventRecordDetail fields populated by the shared SDK sleep service
SLEEP_FIELDS: frozenset[str] = frozenset(
    {
        "sleep_total_duration_minutes",
        "sleep_time_in_bed_minutes",
        "sleep_efficiency_score",
        "sleep_deep_minutes",
        "sleep_rem_minutes",
        "sleep_light_minutes",
        "sleep_awake_minutes",
        "is_nap",
        "sleep_stages",
    }
)

MEAL_FIELDS: frozenset[str] = frozenset({"title", "meal_type", "nutrients"})

REPRODUCTIVE_HEALTH_TYPES = HEALTHKIT_REPRODUCTIVE_HEALTH_TYPES

SYMPTOM_TYPES: frozenset[SymptomType] = frozenset(SDK_TYPE_TO_SYMPTOM_TYPE.values())

HEALTH_EVENT_TYPES: frozenset[HealthEventType] = frozenset(SDK_TYPE_TO_HEALTH_EVENT_TYPE.values())

HEALTH_SCORES: frozenset[HealthScoreCategory] = frozenset()
