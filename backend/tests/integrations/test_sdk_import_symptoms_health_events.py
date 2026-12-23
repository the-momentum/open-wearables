"""HealthKit symptoms and health events sent in `data.records[]` become `symptom` and `health_event` events."""

import json
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from app.constants.app_health_types import APP_HEALTH_TYPES
from app.constants.series_types.sdk.health_events import SDK_HEALTH_EVENT_VALUES, SDK_TYPE_TO_HEALTH_EVENT_TYPE
from app.constants.series_types.sdk.symptoms import SDK_SYMPTOM_VALUES, SDK_TYPE_TO_SYMPTOM_TYPE
from app.models import DataSource, EventRecord, HealthEventDetails, SymptomDetails
from app.schemas.enums import (
    HEALTH_EVENT_VALUE_ENUMS,
    SYMPTOM_VALUE_ENUMS,
    HealthEventType,
    SymptomSeverity,
    SymptomType,
)
from app.services.sdk.import_service import ImportService
from tests.factories import UserFactory

HK = "HKCategoryTypeIdentifier"

SEVERITY = {0: "unspecified", 1: "not_present", 2: "mild", 3: "moderate", 4: "severe"}
PRESENCE = {0: "present", 1: "not_present"}
NO_VALUE = {0: None}

# Every HealthKit identifier (without its prefix), what it is stored as, and each of its values, from Apple's headers.
SYMPTOMS: dict[str, tuple[str, dict[int, str]]] = {
    "AbdominalCramps": ("abdominal_cramps", SEVERITY),
    "Acne": ("acne", SEVERITY),
    "AppetiteChanges": ("appetite_changes", {0: "unspecified", 1: "no_change", 2: "decreased", 3: "increased"}),
    "BladderIncontinence": ("bladder_incontinence", SEVERITY),
    "Bloating": ("bloating", SEVERITY),
    "BreastPain": ("breast_pain", SEVERITY),
    "ChestTightnessOrPain": ("chest_tightness_or_pain", SEVERITY),
    "Chills": ("chills", SEVERITY),
    "Constipation": ("constipation", SEVERITY),
    "Coughing": ("coughing", SEVERITY),
    "Diarrhea": ("diarrhea", SEVERITY),
    "Dizziness": ("dizziness", SEVERITY),
    "DrySkin": ("dry_skin", SEVERITY),
    "Fainting": ("fainting", SEVERITY),
    "Fatigue": ("fatigue", SEVERITY),
    "Fever": ("fever", SEVERITY),
    "GeneralizedBodyAche": ("generalized_body_ache", SEVERITY),
    "HairLoss": ("hair_loss", SEVERITY),
    "Headache": ("headache", SEVERITY),
    "Heartburn": ("heartburn", SEVERITY),
    "HotFlashes": ("hot_flashes", SEVERITY),
    "LossOfSmell": ("loss_of_smell", SEVERITY),
    "LossOfTaste": ("loss_of_taste", SEVERITY),
    "LowerBackPain": ("lower_back_pain", SEVERITY),
    "MemoryLapse": ("memory_lapse", SEVERITY),
    "MoodChanges": ("mood_changes", PRESENCE),
    "Nausea": ("nausea", SEVERITY),
    "NightSweats": ("night_sweats", SEVERITY),
    "PelvicPain": ("pelvic_pain", SEVERITY),
    "RapidPoundingOrFlutteringHeartbeat": ("rapid_or_fluttering_heartbeat", SEVERITY),
    "RunnyNose": ("runny_nose", SEVERITY),
    "ShortnessOfBreath": ("shortness_of_breath", SEVERITY),
    "SinusCongestion": ("sinus_congestion", SEVERITY),
    "SkippedHeartbeat": ("skipped_heartbeat", SEVERITY),
    "SleepChanges": ("sleep_changes", PRESENCE),
    "SoreThroat": ("sore_throat", SEVERITY),
    "VaginalDryness": ("vaginal_dryness", SEVERITY),
    "Vomiting": ("vomiting", SEVERITY),
    "Wheezing": ("wheezing", SEVERITY),
}
HEALTH_EVENTS: dict[str, tuple[str, dict[int, str] | dict[int, None]]] = {
    "HighHeartRateEvent": ("high_heart_rate_event", NO_VALUE),
    "LowHeartRateEvent": ("low_heart_rate_event", NO_VALUE),
    "IrregularHeartRhythmEvent": ("irregular_heart_rhythm_event", NO_VALUE),
    "HypertensionEvent": ("hypertension_event", NO_VALUE),
    "SleepApneaEvent": ("sleep_apnea_event", NO_VALUE),
    "HandwashingEvent": ("handwashing_event", NO_VALUE),
    "ToothbrushingEvent": ("toothbrushing_event", NO_VALUE),
    "MindfulSession": ("mindful_session", NO_VALUE),
    "AppleStandHour": ("stand_hour", {0: "stood", 1: "idle"}),
    "AppleWalkingSteadinessEvent": (
        "walking_steadiness_event",
        {1: "initial_low", 2: "initial_very_low", 3: "repeat_low", 4: "repeat_very_low"},
    ),
    "LowCardioFitnessEvent": ("low_cardio_fitness_event", {1: "low_fitness"}),
    # What HealthKit sends for environmentalAudioExposureEvent
    "AudioExposureEvent": ("environmental_audio_event", {1: "momentary_limit"}),
    "HeadphoneAudioExposureEvent": ("headphone_audio_event", {1: "seven_day_limit"}),
}


@pytest.fixture
def import_service() -> ImportService:
    return ImportService()


def _record(record_id: str, name: str, value: float, **fields: Any) -> dict[str, Any]:
    return {
        "id": record_id,
        "type": f"{HK}{name}",
        "startDate": "2026-11-01T09:00:00Z",
        "endDate": "2026-11-01T10:00:00Z",
        "zoneOffset": "+01:00",
        "source": {"appId": "com.apple.health.4F2A", "deviceModel": "iPhone15,2", "deviceType": "phone"},
        "value": value,
        "unit": None,
        "parentId": None,
        "metadata": None,
        **fields,
    }


def _payload(records: list[dict[str, Any]], **data: Any) -> dict[str, Any]:
    return {
        "provider": "apple",
        "sdkVersion": "1.0.0",
        "syncTimestamp": "2026-11-02T08:00:00Z",
        "data": {"records": records, **data},
    }


def _stored(db: Session, user_id: UUID, category: str) -> dict[str | None, tuple[EventRecord, Any]]:
    model = {"symptom": SymptomDetails, "health_event": HealthEventDetails}[category]
    db.expire_all()
    rows = (
        db.query(EventRecord, model)
        .join(model, model.record_id == EventRecord.id)
        .join(DataSource, EventRecord.data_source_id == DataSource.id)
        .filter(DataSource.user_id == user_id, EventRecord.category == category)
        .all()
    )
    return {record.external_id: (record, detail) for record, detail in rows}


class TestVocabulary:
    def test_the_tables_cover_every_type(self) -> None:
        assert (len(SYMPTOMS), len(HEALTH_EVENTS)) == (39, 13)
        assert {f"{HK}{name}": stored for name, (stored, _) in SYMPTOMS.items()} == SDK_TYPE_TO_SYMPTOM_TYPE
        assert {f"{HK}{name}": stored for name, (stored, _) in HEALTH_EVENTS.items()} == SDK_TYPE_TO_HEALTH_EVENT_TYPE
        assert {stored for stored, _ in SYMPTOMS.values()} == set(SymptomType)
        assert {stored for stored, _ in HEALTH_EVENTS.values()} == set(HealthEventType)

    def test_every_type_fits_the_record_type_column(self) -> None:
        assert all(len(entry_type) <= 32 for entry_type in (*SymptomType, *HealthEventType))

    def test_documented_values_are_the_mapped_ones(self) -> None:
        for sdk_type, symptom in SDK_TYPE_TO_SYMPTOM_TYPE.items():
            assert set(SDK_SYMPTOM_VALUES[sdk_type].values()) == set(SYMPTOM_VALUE_ENUMS.get(symptom, SymptomSeverity))
        mapped = {
            SDK_TYPE_TO_HEALTH_EVENT_TYPE[t]: set(values.values()) for t, values in SDK_HEALTH_EVENT_VALUES.items()
        }
        assert mapped == {event: set(enum) for event, enum in HEALTH_EVENT_VALUE_ENUMS.items()}

    def test_the_app_can_request_every_type(self) -> None:
        names = {name[0].lower() + name[1:] for name in (*SYMPTOMS, *HEALTH_EVENTS)}
        # The SDK names it after Apple's constant, not after the identifier it sends
        names = names - {"audioExposureEvent"} | {"environmentalAudioExposureEvent"}
        assert names <= set(APP_HEALTH_TYPES)


class TestImport:
    @pytest.mark.parametrize(
        ("category", "count_field", "table"),
        [("symptom", "symptoms_saved", SYMPTOMS), ("health_event", "health_events_saved", HEALTH_EVENTS)],
    )
    def test_every_value_of_every_type_is_stored(
        self,
        db: Session,
        import_service: ImportService,
        category: str,
        count_field: str,
        table: dict[str, tuple[str, dict[int, str | None]]],
    ) -> None:
        """All of them share one interval and source, so none may hide another."""
        user = UserFactory()
        expected = {
            f"{name}-{number}": (stored, value)
            for name, (stored, values) in table.items()
            for number, value in values.items()
        }
        records = [
            _record(f"{name}-{number}", name, number) for name, (_, values) in table.items() for number in values
        ]

        result = import_service.load_data(db, _payload(records), str(user.id))

        assert result[count_field] == len(expected)
        assert result["unsupported_types"] == {}
        assert result["records_saved"] == 0
        assert result["spans"].keys() == {f"{HK}{name}" for name in table}
        entries = _stored(db, user.id, category)
        assert {key: (record.type, detail.value) for key, (record, detail) in entries.items()} == expected

    @pytest.mark.parametrize(
        ("category", "name", "number"),
        [
            ("symptom", "Headache", 5),
            ("symptom", "MoodChanges", 2),
            ("symptom", "AppetiteChanges", 4),
            ("health_event", "AppleStandHour", 2),
            ("health_event", "AppleWalkingSteadinessEvent", 0),
            ("health_event", "LowCardioFitnessEvent", 2),
            ("health_event", "MindfulSession", 1),
        ],
    )
    def test_a_number_added_later_keeps_the_entry_without_a_value(
        self, db: Session, import_service: ImportService, category: str, name: str, number: int
    ) -> None:
        user = UserFactory()

        import_service.load_data(db, _payload([_record("new", name, number)]), str(user.id))

        assert _stored(db, user.id, category)["new"][1].value is None

    @pytest.mark.parametrize(
        ("category", "name", "metadata", "values"),
        [
            ("symptom", "Headache", [None, None], [(2, "mild"), (4, "severe")]),
            (
                "health_event",
                "LowHeartRateEvent",
                [{"HKHeartRateEventThreshold": "40 count/min"}, None],
                [(0, None), (0, None)],
            ),
        ],
    )
    def test_a_resend_updates_the_entry_in_place(
        self,
        db: Session,
        import_service: ImportService,
        mocker: MockerFixture,
        category: str,
        name: str,
        metadata: list[dict[str, str] | None],
        values: list[tuple[int, str | None]],
    ) -> None:
        mocker.patch("app.services.event_record_service.svix_service.is_enabled", return_value=True)
        created = mocker.patch("app.services.event_record_service.on_health_entry_created", autospec=True)
        user = UserFactory()
        first = _record("same", name, values[0][0], metadata=metadata[0])
        edited = _record("same", name, values[1][0], metadata=metadata[1], endDate="2026-11-01T11:30:00Z")

        saved = [
            import_service.load_data(db, _payload([record]), str(user.id))[f"{category}s_saved"]  # ty: ignore[invalid-key]
            for record in (first, edited)
        ]

        assert saved == [1, 0]
        created.assert_called_once()
        assert created.call_args.args == (f"{category}.created",)
        assert created.call_args.kwargs["detail"]["value"] == values[0][1]
        entries = _stored(db, user.id, category)
        assert len(entries) == 1
        record, detail = entries["same"]
        assert detail.value == values[1][1]
        assert record.start_datetime == datetime(2026, 11, 1, 9, tzinfo=timezone.utc)
        assert record.end_datetime == datetime(2026, 11, 1, 11, 30, tzinfo=timezone.utc)
        assert record.zone_offset == "+01:00"
        source = db.get(DataSource, record.data_source_id)
        assert source is not None
        assert (source.provider, source.source, source.device_model) == ("apple", "com.apple.health.4F2A", "iPhone15,2")
        if category == "health_event":
            # The new delivery is the whole record
            assert (detail.threshold, detail.threshold_unit) == (None, None)

    def test_a_record_without_id_is_skipped(self, db: Session, import_service: ImportService) -> None:
        user = UserFactory()
        record = _record("x", "Headache", 2) | {"id": None}

        result = import_service.load_data(db, _payload([record]), str(user.id))

        assert result["symptoms_saved"] == 0
        assert _stored(db, user.id, "symptom") == {}

    def test_a_mixed_batch_stores_each_record_in_its_place(
        self, db: Session, import_service: ImportService, mocker: MockerFixture
    ) -> None:
        save_sleep = mocker.patch("app.services.sdk.import_service.save_sleep", autospec=True, return_value=True)
        user = UserFactory()
        payload = _payload(
            [
                _record("flow", "MenstrualFlow", 3),
                _record("headache", "Headache", 1),
                _record("mindful", "MindfulSession", 0),
                _record("hr", "", 61, unit="count/min") | {"type": "HKQuantityTypeIdentifierHeartRate"},
                _record("later", "SomethingNew", 0),
            ],
            sleep=[
                {
                    "id": "night",
                    "stage": "deep",
                    "startDate": "2026-11-01T00:00:00Z",
                    "endDate": "2026-11-01T06:00:00Z",
                    "zoneOffset": "+01:00",
                    "source": None,
                }
            ],
        )

        response = import_service.import_data_from_request(db, json.dumps(payload), "application/json", str(user.id))

        assert response.status_code == 200
        assert (response.reproductive_health_saved, response.symptoms_saved, response.health_events_saved) == (1, 1, 1)
        assert (response.records_saved, response.sleep_saved, response.workouts_saved) == (1, 1, 0)
        assert response.types == ["heart_rate"]
        save_sleep.assert_called_once()
        stored = (
            db.query(EventRecord.category, EventRecord.type)
            .join(DataSource, EventRecord.data_source_id == DataSource.id)
            .filter(DataSource.user_id == user.id)
        )
        assert {tuple(row) for row in stored} == {
            ("reproductive_health", "menstrual_flow"),
            ("symptom", "headache"),
            ("health_event", "mindful_session"),
        }


class TestThreshold:
    @pytest.mark.parametrize(
        ("name", "metadata", "expected"),
        [
            ("HighHeartRateEvent", {"HKHeartRateEventThreshold": "120 count/min"}, (120, "count/min")),
            ("LowHeartRateEvent", {"HKHeartRateEventThreshold": "40 count/min"}, (40, "count/min")),
            ("LowCardioFitnessEvent", {"HKLowCardioFitnessEventThreshold": "31.5 mL/min·kg"}, (31.5, "mL/min·kg")),
            ("LowHeartRateEvent", {"HKHeartRateEventThreshold": "40"}, (40, None)),
            # Missing or unreadable: the entry stays
            ("HighHeartRateEvent", None, (None, None)),
            ("HighHeartRateEvent", {"HKHeartRateEventThreshold": "high"}, (None, None)),
            ("HighHeartRateEvent", {"HKHeartRateEventThreshold": "nan count/min"}, (None, None)),
            ("HighHeartRateEvent", {"HKHeartRateEventThreshold": "99999999999 count/min"}, (None, None)),
            ("HighHeartRateEvent", {"HKHeartRateEventThreshold": f"120 {'x' * 40}"}, (None, None)),
            ("HighHeartRateEvent", {"HKHeartRateEventThreshold": "120 \x00"}, (None, None)),
            ("HighHeartRateEvent", {"HKHeartRateEventThreshold": None}, (None, None)),
            # Not an alert that has one
            ("MindfulSession", {"HKHeartRateEventThreshold": "120 count/min"}, (None, None)),
        ],
    )
    def test_threshold_comes_from_metadata(
        self,
        db: Session,
        import_service: ImportService,
        name: str,
        metadata: dict[str, str | None] | None,
        expected: tuple[float | None, str | None],
    ) -> None:
        user = UserFactory()

        import_service.load_data(db, _payload([_record("alert", name, 0, metadata=metadata)]), str(user.id))

        _, detail = _stored(db, user.id, "health_event")["alert"]
        assert (detail.threshold, detail.threshold_unit) == expected
        assert detail.audio_level_db is None


class TestAudioLevel:
    @pytest.mark.parametrize(
        ("name", "value"),
        [("AudioExposureEvent", "momentary_limit"), ("HeadphoneAudioExposureEvent", "seven_day_limit")],
    )
    @pytest.mark.parametrize(
        ("metadata", "expected"),
        [
            ({"HKAudioExposureLevel": "90.25 dBASPL"}, 90.25),
            ({"HKAudioExposureLevel": "80"}, 80),
            # Missing or unreadable: the entry stays
            (None, None),
            ({}, None),
            ({"HKAudioExposureLevel": "loud"}, None),
            ({"HKAudioExposureLevel": "2 Pa"}, None),
        ],
    )
    def test_the_level_is_not_a_threshold(
        self,
        db: Session,
        import_service: ImportService,
        name: str,
        value: str,
        metadata: dict[str, str | None] | None,
        expected: float | None,
    ) -> None:
        user = UserFactory()

        import_service.load_data(db, _payload([_record("loud", name, 1, metadata=metadata)]), str(user.id))

        _, detail = _stored(db, user.id, "health_event")["loud"]
        assert detail.value == value
        assert detail.audio_level_db == expected
        assert (detail.threshold, detail.threshold_unit) == (None, None)

    def test_only_audio_events_have_a_level(self, db: Session, import_service: ImportService) -> None:
        user = UserFactory()
        record = _record("mindful", "MindfulSession", 0, metadata={"HKAudioExposureLevel": "90 dBASPL"})

        import_service.load_data(db, _payload([record]), str(user.id))

        assert _stored(db, user.id, "health_event")["mindful"][1].audio_level_db is None


class TestWebhooks:
    def test_new_entries_are_dispatched(
        self, db: Session, import_service: ImportService, mocker: MockerFixture
    ) -> None:
        mocker.patch("app.services.event_record_service.svix_service.is_enabled", return_value=True)
        dispatch = mocker.patch("app.services.outgoing_webhooks.events._dispatch", autospec=True)
        user = UserFactory()
        records = [
            _record("headache", "Headache", 1),
            _record("alert", "HighHeartRateEvent", 0, metadata={"HKHeartRateEventThreshold": "120 count/min"}),
        ]

        import_service.load_data(db, _payload(records), str(user.id))

        sent = {call.args[0]: call for call in dispatch.call_args_list}
        assert sent.keys() == {"symptom.created", "health_event.created"}
        symptom, _ = _stored(db, user.id, "symptom")["headache"]
        call = sent["symptom.created"]
        assert call.kwargs["idempotency_key"] == f"symptom.created.{symptom.id}"
        assert call.kwargs["channels"] == [f"user.{user.id}"]
        assert call.args[1] == {
            "type": "symptom.created",
            "data": {
                "id": str(symptom.id),
                "user_id": str(user.id),
                "type": "headache",
                "start_time": "2026-11-01T09:00:00+00:00",
                "end_time": "2026-11-01T10:00:00+00:00",
                "zone_offset": "+01:00",
                "source": {"provider": "apple", "device": "iPhone15,2"},
                "value": "not_present",
                "sync": None,
            },
        }
        alert = sent["health_event.created"].args[1]["data"]
        assert (alert["type"], alert["value"]) == ("high_heart_rate_event", None)
        assert (alert["threshold"], alert["threshold_unit"], alert["audio_level_db"]) == (120.0, "count/min", None)

    def test_an_audio_event_is_dispatched_with_its_level(
        self, db: Session, import_service: ImportService, mocker: MockerFixture
    ) -> None:
        mocker.patch("app.services.event_record_service.svix_service.is_enabled", return_value=True)
        dispatch = mocker.patch("app.services.outgoing_webhooks.events._dispatch", autospec=True)
        user = UserFactory()
        record = _record("loud", "AudioExposureEvent", 1, metadata={"HKAudioExposureLevel": "90.25 dBASPL"})

        import_service.load_data(db, _payload([record]), str(user.id))

        event = dispatch.call_args.args[1]["data"]
        assert (event["type"], event["value"]) == ("environmental_audio_event", "momentary_limit")
        assert (event["threshold"], event["threshold_unit"], event["audio_level_db"]) == (None, None, 90.25)
