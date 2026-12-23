"""HealthKit symptom types and values, mapped to the normalized vocabulary."""

from app.schemas.enums import AppetiteChange, SymptomPresence, SymptomSeverity, SymptomType

_HK = "HKCategoryTypeIdentifier"

SDK_TYPE_TO_SYMPTOM_TYPE: dict[str, SymptomType] = {
    f"{_HK}AbdominalCramps": SymptomType.ABDOMINAL_CRAMPS,
    f"{_HK}Acne": SymptomType.ACNE,
    f"{_HK}AppetiteChanges": SymptomType.APPETITE_CHANGES,
    f"{_HK}BladderIncontinence": SymptomType.BLADDER_INCONTINENCE,
    f"{_HK}Bloating": SymptomType.BLOATING,
    f"{_HK}BreastPain": SymptomType.BREAST_PAIN,
    f"{_HK}ChestTightnessOrPain": SymptomType.CHEST_TIGHTNESS_OR_PAIN,
    f"{_HK}Chills": SymptomType.CHILLS,
    f"{_HK}Constipation": SymptomType.CONSTIPATION,
    f"{_HK}Coughing": SymptomType.COUGHING,
    f"{_HK}Diarrhea": SymptomType.DIARRHEA,
    f"{_HK}Dizziness": SymptomType.DIZZINESS,
    f"{_HK}DrySkin": SymptomType.DRY_SKIN,
    f"{_HK}Fainting": SymptomType.FAINTING,
    f"{_HK}Fatigue": SymptomType.FATIGUE,
    f"{_HK}Fever": SymptomType.FEVER,
    f"{_HK}GeneralizedBodyAche": SymptomType.GENERALIZED_BODY_ACHE,
    f"{_HK}HairLoss": SymptomType.HAIR_LOSS,
    f"{_HK}Headache": SymptomType.HEADACHE,
    f"{_HK}Heartburn": SymptomType.HEARTBURN,
    f"{_HK}HotFlashes": SymptomType.HOT_FLASHES,
    f"{_HK}LossOfSmell": SymptomType.LOSS_OF_SMELL,
    f"{_HK}LossOfTaste": SymptomType.LOSS_OF_TASTE,
    f"{_HK}LowerBackPain": SymptomType.LOWER_BACK_PAIN,
    f"{_HK}MemoryLapse": SymptomType.MEMORY_LAPSE,
    f"{_HK}MoodChanges": SymptomType.MOOD_CHANGES,
    f"{_HK}Nausea": SymptomType.NAUSEA,
    f"{_HK}NightSweats": SymptomType.NIGHT_SWEATS,
    f"{_HK}PelvicPain": SymptomType.PELVIC_PAIN,
    f"{_HK}RapidPoundingOrFlutteringHeartbeat": SymptomType.RAPID_OR_FLUTTERING_HEARTBEAT,
    f"{_HK}RunnyNose": SymptomType.RUNNY_NOSE,
    f"{_HK}ShortnessOfBreath": SymptomType.SHORTNESS_OF_BREATH,
    f"{_HK}SinusCongestion": SymptomType.SINUS_CONGESTION,
    f"{_HK}SkippedHeartbeat": SymptomType.SKIPPED_HEARTBEAT,
    f"{_HK}SleepChanges": SymptomType.SLEEP_CHANGES,
    f"{_HK}SoreThroat": SymptomType.SORE_THROAT,
    f"{_HK}VaginalDryness": SymptomType.VAGINAL_DRYNESS,
    f"{_HK}Vomiting": SymptomType.VOMITING,
    f"{_HK}Wheezing": SymptomType.WHEEZING,
}

# HKCategoryValueSeverity
_SEVERITY: dict[int, str] = {
    0: SymptomSeverity.UNSPECIFIED,
    1: SymptomSeverity.NOT_PRESENT,
    2: SymptomSeverity.MILD,
    3: SymptomSeverity.MODERATE,
    4: SymptomSeverity.SEVERE,
}
# HKCategoryValuePresence
_PRESENCE: dict[int, str] = {0: SymptomPresence.PRESENT, 1: SymptomPresence.NOT_PRESENT}

# An SDK type's `value` number -> normalized value.
SDK_SYMPTOM_VALUES: dict[str, dict[int, str]] = {
    **dict.fromkeys(SDK_TYPE_TO_SYMPTOM_TYPE, _SEVERITY),
    f"{_HK}MoodChanges": _PRESENCE,
    f"{_HK}SleepChanges": _PRESENCE,
    # HKCategoryValueAppetiteChanges
    f"{_HK}AppetiteChanges": {
        0: AppetiteChange.UNSPECIFIED,
        1: AppetiteChange.NO_CHANGE,
        2: AppetiteChange.DECREASED,
        3: AppetiteChange.INCREASED,
    },
}
