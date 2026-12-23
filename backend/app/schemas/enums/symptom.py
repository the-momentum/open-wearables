from enum import StrEnum


class SymptomType(StrEnum):
    """What a symptom entry records, named after its HealthKit type.

    Stored in ``event_record.type`` (at most 32 characters).
    """

    ABDOMINAL_CRAMPS = "abdominal_cramps"
    ACNE = "acne"
    APPETITE_CHANGES = "appetite_changes"
    BLADDER_INCONTINENCE = "bladder_incontinence"
    BLOATING = "bloating"
    BREAST_PAIN = "breast_pain"
    CHEST_TIGHTNESS_OR_PAIN = "chest_tightness_or_pain"
    CHILLS = "chills"
    CONSTIPATION = "constipation"
    COUGHING = "coughing"
    DIARRHEA = "diarrhea"
    DIZZINESS = "dizziness"
    DRY_SKIN = "dry_skin"
    FAINTING = "fainting"
    FATIGUE = "fatigue"
    FEVER = "fever"
    GENERALIZED_BODY_ACHE = "generalized_body_ache"
    HAIR_LOSS = "hair_loss"
    HEADACHE = "headache"
    HEARTBURN = "heartburn"
    HOT_FLASHES = "hot_flashes"
    LOSS_OF_SMELL = "loss_of_smell"
    LOSS_OF_TASTE = "loss_of_taste"
    LOWER_BACK_PAIN = "lower_back_pain"
    MEMORY_LAPSE = "memory_lapse"
    MOOD_CHANGES = "mood_changes"
    NAUSEA = "nausea"
    NIGHT_SWEATS = "night_sweats"
    PELVIC_PAIN = "pelvic_pain"
    # RapidPoundingOrFlutteringHeartbeat, shortened to fit the column
    RAPID_OR_FLUTTERING_HEARTBEAT = "rapid_or_fluttering_heartbeat"
    RUNNY_NOSE = "runny_nose"
    SHORTNESS_OF_BREATH = "shortness_of_breath"
    SINUS_CONGESTION = "sinus_congestion"
    SKIPPED_HEARTBEAT = "skipped_heartbeat"
    SLEEP_CHANGES = "sleep_changes"
    SORE_THROAT = "sore_throat"
    VAGINAL_DRYNESS = "vaginal_dryness"
    VOMITING = "vomiting"
    WHEEZING = "wheezing"


class SymptomSeverity(StrEnum):
    UNSPECIFIED = "unspecified"
    # Logged as absent: the user said they do not have the symptom
    NOT_PRESENT = "not_present"
    MILD = "mild"
    MODERATE = "moderate"
    SEVERE = "severe"


class SymptomPresence(StrEnum):
    PRESENT = "present"
    NOT_PRESENT = "not_present"


class AppetiteChange(StrEnum):
    UNSPECIFIED = "unspecified"
    NO_CHANGE = "no_change"
    DECREASED = "decreased"
    INCREASED = "increased"


# The types that do not take a SymptomSeverity.
SYMPTOM_VALUE_ENUMS: dict[SymptomType, type[StrEnum]] = {
    SymptomType.APPETITE_CHANGES: AppetiteChange,
    SymptomType.MOOD_CHANGES: SymptomPresence,
    SymptomType.SLEEP_CHANGES: SymptomPresence,
}
