"""HealthKit health event types, values and metadata, mapped to the normalized vocabulary."""

from app.schemas.enums import (
    CardioFitnessLevel,
    EnvironmentalAudioLimit,
    HeadphoneAudioLimit,
    HealthEventType,
    StandHour,
    WalkingSteadinessLevel,
)

_HK = "HKCategoryTypeIdentifier"
# What HealthKit sends for environmentalAudioExposureEvent: the constant was renamed in iOS 14, its string was not
_HK_ENVIRONMENTAL_AUDIO = f"{_HK}AudioExposureEvent"

SDK_TYPE_TO_HEALTH_EVENT_TYPE: dict[str, HealthEventType] = {
    f"{_HK}HighHeartRateEvent": HealthEventType.HIGH_HEART_RATE_EVENT,
    f"{_HK}LowHeartRateEvent": HealthEventType.LOW_HEART_RATE_EVENT,
    f"{_HK}IrregularHeartRhythmEvent": HealthEventType.IRREGULAR_HEART_RHYTHM_EVENT,
    f"{_HK}HypertensionEvent": HealthEventType.HYPERTENSION_EVENT,
    f"{_HK}SleepApneaEvent": HealthEventType.SLEEP_APNEA_EVENT,
    f"{_HK}LowCardioFitnessEvent": HealthEventType.LOW_CARDIO_FITNESS_EVENT,
    f"{_HK}AppleWalkingSteadinessEvent": HealthEventType.WALKING_STEADINESS_EVENT,
    _HK_ENVIRONMENTAL_AUDIO: HealthEventType.ENVIRONMENTAL_AUDIO_EVENT,
    f"{_HK}HeadphoneAudioExposureEvent": HealthEventType.HEADPHONE_AUDIO_EVENT,
    f"{_HK}AppleStandHour": HealthEventType.STAND_HOUR,
    f"{_HK}HandwashingEvent": HealthEventType.HANDWASHING_EVENT,
    f"{_HK}ToothbrushingEvent": HealthEventType.TOOTHBRUSHING_EVENT,
    f"{_HK}MindfulSession": HealthEventType.MINDFUL_SESSION,
}

# An SDK type's `value` number -> normalized value. A type not listed carries no value: the entry
# itself is the signal (HealthKit sends 0).
SDK_HEALTH_EVENT_VALUES: dict[str, dict[int, str]] = {
    # HKCategoryValueAppleStandHour: 0 is "stood"
    f"{_HK}AppleStandHour": {0: StandHour.STOOD, 1: StandHour.IDLE},
    # HKCategoryValueAppleWalkingSteadinessEvent
    f"{_HK}AppleWalkingSteadinessEvent": {
        1: WalkingSteadinessLevel.INITIAL_LOW,
        2: WalkingSteadinessLevel.INITIAL_VERY_LOW,
        3: WalkingSteadinessLevel.REPEAT_LOW,
        4: WalkingSteadinessLevel.REPEAT_VERY_LOW,
    },
    # HKCategoryValueLowCardioFitnessEvent
    f"{_HK}LowCardioFitnessEvent": {1: CardioFitnessLevel.LOW_FITNESS},
    # HKCategoryValueEnvironmentalAudioExposureEvent
    _HK_ENVIRONMENTAL_AUDIO: {1: EnvironmentalAudioLimit.MOMENTARY_LIMIT},
    # HKCategoryValueHeadphoneAudioExposureEvent
    f"{_HK}HeadphoneAudioExposureEvent": {1: HeadphoneAudioLimit.SEVEN_DAY_LIMIT},
}

# The metadata key holding the threshold that triggered an alert, e.g. "120 count/min"
SDK_HEALTH_EVENT_THRESHOLD_KEYS: dict[str, str] = {
    f"{_HK}HighHeartRateEvent": "HKHeartRateEventThreshold",
    f"{_HK}LowHeartRateEvent": "HKHeartRateEventThreshold",
    f"{_HK}LowCardioFitnessEvent": "HKLowCardioFitnessEventThreshold",
}

# The audio events carry the level that was measured, not the limit it passed, e.g. "90 dBASPL"
SDK_AUDIO_LEVEL_KEY = "HKAudioExposureLevel"
SDK_AUDIO_LEVEL_UNIT = "dBASPL"
SDK_AUDIO_EVENT_TYPES = frozenset({_HK_ENVIRONMENTAL_AUDIO, f"{_HK}HeadphoneAudioExposureEvent"})
