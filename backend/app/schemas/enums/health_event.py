from enum import StrEnum


class HealthEventType(StrEnum):
    """What a health event records: an alert the phone or watch raised, or a short activity it logged.

    Stored in ``event_record.type`` (at most 32 characters).
    """

    HIGH_HEART_RATE_EVENT = "high_heart_rate_event"
    LOW_HEART_RATE_EVENT = "low_heart_rate_event"
    IRREGULAR_HEART_RHYTHM_EVENT = "irregular_heart_rhythm_event"
    HYPERTENSION_EVENT = "hypertension_event"
    SLEEP_APNEA_EVENT = "sleep_apnea_event"
    LOW_CARDIO_FITNESS_EVENT = "low_cardio_fitness_event"
    WALKING_STEADINESS_EVENT = "walking_steadiness_event"
    # EnvironmentalAudioExposureEvent and HeadphoneAudioExposureEvent, shortened to fit the column
    ENVIRONMENTAL_AUDIO_EVENT = "environmental_audio_event"
    HEADPHONE_AUDIO_EVENT = "headphone_audio_event"
    STAND_HOUR = "stand_hour"
    HANDWASHING_EVENT = "handwashing_event"
    TOOTHBRUSHING_EVENT = "toothbrushing_event"
    MINDFUL_SESSION = "mindful_session"


class StandHour(StrEnum):
    STOOD = "stood"
    IDLE = "idle"


class WalkingSteadinessLevel(StrEnum):
    INITIAL_LOW = "initial_low"
    INITIAL_VERY_LOW = "initial_very_low"
    REPEAT_LOW = "repeat_low"
    REPEAT_VERY_LOW = "repeat_very_low"


class CardioFitnessLevel(StrEnum):
    LOW_FITNESS = "low_fitness"


class EnvironmentalAudioLimit(StrEnum):
    MOMENTARY_LIMIT = "momentary_limit"


class HeadphoneAudioLimit(StrEnum):
    SEVEN_DAY_LIMIT = "seven_day_limit"


# The values each type takes; a type not listed has none.
HEALTH_EVENT_VALUE_ENUMS: dict[HealthEventType, type[StrEnum]] = {
    HealthEventType.STAND_HOUR: StandHour,
    HealthEventType.WALKING_STEADINESS_EVENT: WalkingSteadinessLevel,
    HealthEventType.LOW_CARDIO_FITNESS_EVENT: CardioFitnessLevel,
    HealthEventType.ENVIRONMENTAL_AUDIO_EVENT: EnvironmentalAudioLimit,
    HealthEventType.HEADPHONE_AUDIO_EVENT: HeadphoneAudioLimit,
}
