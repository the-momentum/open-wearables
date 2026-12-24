"""
Tests for Apple HealthKit sleep service processing.

Tests the sleep pipeline (handle_sleep_data, _apply_transition, _calculate_final_metrics,
finish_sleep) using synthetic payloads modeled after real Apple HealthKit SDK data.

Apple Watch sleep data patterns:
- Older Apple Watch (pre-watchOS 9): only "in_bed" and "sleeping" stages
- Newer Apple Watch (watchOS 9+): "in_bed", "awake", "light", "deep", "rem" stages
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
import redis
import time_machine
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from app.constants.series_types.sdk import SleepPhase
from app.constants.sleep import SleepStageType
from app.integrations.celery.tasks.finalize_stale_sleep_task import finalize_stale_sleeps
from app.integrations.redis_client import get_redis_client
from app.models import DataSource, EventRecord, HealthScore, SleepDetails, User
from app.schemas.enums import DeviceType, HealthScoreCategory, ProviderName
from app.schemas.model_crud.activities import (
    EventRecordCreate,
    EventRecordDetailCreate,
)
from app.schemas.providers.mobile_sdk import (
    SleepState,
    SleepStateStage,
    SyncRequest,
)
from app.services.sdk.sleep_service import (
    _apply_transition,
    _calculate_final_metrics,
    _create_new_sleep_state,
    _drop_leading_awake,
    active_users_key,
    finish_sleep,
    handle_sleep_data,
    is_ready_to_finish,
    load_sleep_states,
)
from app.utils.security import create_access_token
from tests.factories import UserFactory


def _dt(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def _sleep_sessions(db: Session, user: User) -> list[EventRecord]:
    """Return the sleep sessions stored for a user."""
    return (
        db.query(EventRecord)
        .join(DataSource, EventRecord.data_source_id == DataSource.id)
        .filter(DataSource.user_id == user.id, EventRecord.category == "sleep")
        .all()
    )


def _stages(*stages: tuple[str, str, str]) -> list[SleepStateStage]:
    """Build state stages from (stage, start, end) tuples."""
    return [
        SleepStateStage(stage=SleepStageType(stage), start_time=_dt(start), end_time=_dt(end))
        for stage, start, end in stages
    ]


def _sleep_request(*samples: tuple[str, str, str, str], source: dict[str, str] | None = None) -> SyncRequest:
    """Build an SDK sleep upload from (id, stage, start, end) tuples."""
    source = source or {"name": "Apple Watch", "device_type": "watch", "device_model": "Watch7,1"}
    return SyncRequest.model_validate(
        {
            "provider": "apple",
            "sdkVersion": "1.0.0",
            "syncTimestamp": "2026-03-23T09:00:00Z",
            "data": {
                "records": [],
                "workouts": [],
                "sleep": [
                    {"id": sample_id, "stage": stage, "startDate": start, "endDate": end, "source": source}
                    for sample_id, stage, start, end in samples
                ],
            },
        }
    )


# ---------------------------------------------------------------------------
# Synthetic payload: older Apple Watch (pre-watchOS 9) with sleeping + in_bed
# Mimics pattern: Watch sends "sleeping" segments, iPhone sends "in_bed"
# ---------------------------------------------------------------------------
OLD_WATCH_PAYLOAD = {
    "provider": "apple",
    "sdkVersion": "0.5.0",
    "syncTimestamp": "2026-03-11T13:28:04Z",
    "data": {
        "records": [],
        "workouts": [],
        "sleep": [
            {
                "id": "aaaa1111-0000-0000-0000-000000000001",
                "parentId": None,
                "stage": "sleeping",
                "startDate": "2026-03-10T23:00:00Z",
                "endDate": "2026-03-10T23:50:00Z",
                "source": {
                    "device_type": "watch",
                    "device_model": "Watch3,3",
                },
            },
            {
                "id": "aaaa1111-0000-0000-0000-000000000002",
                "parentId": None,
                "stage": "sleeping",
                "startDate": "2026-03-10T23:52:00Z",
                "endDate": "2026-03-11T00:45:00Z",
                "source": {
                    "device_type": "watch",
                    "device_model": "Watch3,3",
                },
            },
            {
                "id": "aaaa1111-0000-0000-0000-000000000003",
                "parentId": None,
                "stage": "sleeping",
                "startDate": "2026-03-11T00:47:00Z",
                "endDate": "2026-03-11T01:30:00Z",
                "source": {
                    "device_type": "watch",
                    "device_model": "Watch3,3",
                },
            },
            {
                "id": "aaaa1111-0000-0000-0000-000000000004",
                "parentId": None,
                "stage": "in_bed",
                "startDate": "2026-03-10T22:55:00Z",
                "endDate": "2026-03-11T01:35:00Z",
                "source": {
                    "device_type": "phone",
                    "device_model": "iPhone15,2",
                },
            },
        ],
    },
}

# ---------------------------------------------------------------------------
# Synthetic payload: detailed stages (watchOS 9+ style)
# ---------------------------------------------------------------------------
DETAILED_STAGES_PAYLOAD = {
    "provider": "apple",
    "sdkVersion": "1.0.0",
    "syncTimestamp": "2026-03-11T13:28:04Z",
    "data": {
        "records": [],
        "workouts": [],
        "sleep": [
            {
                "id": "A001",
                "stage": "in_bed",
                "startDate": "2026-03-10T22:00:00Z",
                "endDate": "2026-03-11T06:00:00Z",
                "source": {"device_type": "phone", "device_model": "iPhone15,2"},
            },
            {
                "id": "A002",
                "stage": "light",
                "startDate": "2026-03-10T22:15:00Z",
                "endDate": "2026-03-10T23:00:00Z",
                "source": {"device_type": "watch", "device_model": "Watch7,1"},
            },
            {
                "id": "A003",
                "stage": "deep",
                "startDate": "2026-03-10T23:00:00Z",
                "endDate": "2026-03-11T00:30:00Z",
                "source": {"device_type": "watch", "device_model": "Watch7,1"},
            },
            {
                "id": "A004",
                "stage": "rem",
                "startDate": "2026-03-11T00:30:00Z",
                "endDate": "2026-03-11T01:15:00Z",
                "source": {"device_type": "watch", "device_model": "Watch7,1"},
            },
            {
                "id": "A005",
                "stage": "awake",
                "startDate": "2026-03-11T01:15:00Z",
                "endDate": "2026-03-11T01:25:00Z",
                "source": {"device_type": "watch", "device_model": "Watch7,1"},
            },
            {
                "id": "A006",
                "stage": "deep",
                "startDate": "2026-03-11T01:25:00Z",
                "endDate": "2026-03-11T02:30:00Z",
                "source": {"device_type": "watch", "device_model": "Watch7,1"},
            },
            {
                "id": "A007",
                "stage": "light",
                "startDate": "2026-03-11T02:30:00Z",
                "endDate": "2026-03-11T04:00:00Z",
                "source": {"device_type": "watch", "device_model": "Watch7,1"},
            },
            {
                "id": "A008",
                "stage": "rem",
                "startDate": "2026-03-11T04:00:00Z",
                "endDate": "2026-03-11T05:00:00Z",
                "source": {"device_type": "watch", "device_model": "Watch7,1"},
            },
            {
                "id": "A009",
                "stage": "light",
                "startDate": "2026-03-11T05:00:00Z",
                "endDate": "2026-03-11T05:45:00Z",
                "source": {"device_type": "watch", "device_model": "Watch7,1"},
            },
        ],
    },
}


class TestCalculateFinalMetrics:
    """Tests for _calculate_final_metrics with different stage combinations."""

    def test_sleeping_stages_only(self) -> None:
        """Older Apple Watch data: only 'sleeping' stages should NOT map to deep."""
        stages = [
            SleepStateStage(
                stage=SleepStageType.SLEEPING,
                start_time=_dt("2026-03-10T23:00:00Z"),
                end_time=_dt("2026-03-10T23:50:00Z"),
            ),
            SleepStateStage(
                stage=SleepStageType.SLEEPING,
                start_time=_dt("2026-03-10T23:52:00Z"),
                end_time=_dt("2026-03-11T00:45:00Z"),
            ),
            SleepStateStage(
                stage=SleepStageType.SLEEPING,
                start_time=_dt("2026-03-11T00:47:00Z"),
                end_time=_dt("2026-03-11T01:30:00Z"),
            ),
        ]

        metrics, cleaned = _calculate_final_metrics(stages)

        # "sleeping" should go to sleeping_seconds, NOT deep_seconds
        assert metrics["deep_seconds"] == 0
        assert metrics["light_seconds"] == 0
        assert metrics["rem_seconds"] == 0
        assert metrics["sleeping_seconds"] > 0

        # All cleaned stages should be SLEEPING type
        for s in cleaned:
            assert s.stage == SleepStageType.SLEEPING

        # Total sleeping time: 50min + 53min + 43min = 146min = 8760s
        total_sleeping = metrics["sleeping_seconds"]
        assert total_sleeping == pytest.approx(8760, abs=60)

    def test_sleeping_plus_in_bed(self) -> None:
        """Mixed old-style data: sleeping (watch) + in_bed (phone)."""
        stages = [
            SleepStateStage(
                stage=SleepStageType.SLEEPING,
                start_time=_dt("2026-03-10T23:00:00Z"),
                end_time=_dt("2026-03-11T01:30:00Z"),
            ),
            SleepStateStage(
                stage=SleepStageType.IN_BED,
                start_time=_dt("2026-03-10T22:55:00Z"),
                end_time=_dt("2026-03-11T01:35:00Z"),
            ),
        ]

        metrics, cleaned = _calculate_final_metrics(stages)

        # deep should be 0 — sleeping is not deep
        assert metrics["deep_seconds"] == 0
        assert metrics["sleeping_seconds"] > 0
        # in_bed calculated from in_bed intervals
        assert metrics["in_bed_seconds"] > 0
        # Cleaned stages should only include sleeping (not in_bed)
        assert all(s.stage == SleepStageType.SLEEPING for s in cleaned)

    def test_detailed_stages(self) -> None:
        """Modern Apple Watch data with deep/light/rem/awake breakdown."""
        stages = [
            SleepStateStage(
                stage=SleepStageType.LIGHT, start_time=_dt("2026-03-10T22:15:00Z"), end_time=_dt("2026-03-10T23:00:00Z")
            ),
            SleepStateStage(
                stage=SleepStageType.DEEP, start_time=_dt("2026-03-10T23:00:00Z"), end_time=_dt("2026-03-11T00:30:00Z")
            ),
            SleepStateStage(
                stage=SleepStageType.REM, start_time=_dt("2026-03-11T00:30:00Z"), end_time=_dt("2026-03-11T01:15:00Z")
            ),
            SleepStateStage(
                stage=SleepStageType.AWAKE, start_time=_dt("2026-03-11T01:15:00Z"), end_time=_dt("2026-03-11T01:25:00Z")
            ),
            SleepStateStage(
                stage=SleepStageType.DEEP, start_time=_dt("2026-03-11T01:25:00Z"), end_time=_dt("2026-03-11T02:30:00Z")
            ),
        ]

        metrics, cleaned = _calculate_final_metrics(stages)

        assert metrics["sleeping_seconds"] == 0
        assert metrics["light_seconds"] == 45 * 60  # 45 min
        assert metrics["deep_seconds"] == (90 + 65) * 60  # 155 min
        assert metrics["rem_seconds"] == 45 * 60  # 45 min
        assert metrics["awake_seconds"] == 10 * 60  # 10 min

    def test_in_bed_fallback_includes_sleeping(self) -> None:
        """When no in_bed stages exist, in_bed_seconds should sum all sleep types."""
        stages = [
            SleepStateStage(
                stage=SleepStageType.SLEEPING,
                start_time=_dt("2026-03-11T00:00:00Z"),
                end_time=_dt("2026-03-11T06:00:00Z"),
            ),
        ]

        metrics, _ = _calculate_final_metrics(stages)

        # No in_bed stages → fallback includes sleeping_seconds
        assert metrics["in_bed_seconds"] == metrics["sleeping_seconds"] + metrics["awake_seconds"]

    def test_empty_stages(self) -> None:
        """Empty stages list should return zero metrics."""
        metrics, cleaned = _calculate_final_metrics([])

        assert metrics["sleeping_seconds"] == 0
        assert metrics["deep_seconds"] == 0
        assert metrics["in_bed_seconds"] == 0
        assert cleaned == []

    def test_only_in_bed_treated_as_sleeping(self) -> None:
        """When only in_bed stages exist (no sleep phases), treat in_bed as sleeping."""
        stages = [
            SleepStateStage(
                stage=SleepStageType.IN_BED,
                start_time=_dt("2026-04-10T22:30:00Z"),
                end_time=_dt("2026-04-11T06:00:00Z"),
            ),
        ]

        metrics, cleaned = _calculate_final_metrics(stages)

        # in_bed should be converted to sleeping
        assert metrics["sleeping_seconds"] == 7.5 * 3600
        assert metrics["deep_seconds"] == 0
        assert metrics["light_seconds"] == 0
        assert metrics["rem_seconds"] == 0
        # in_bed_seconds still calculated from original in_bed intervals
        assert metrics["in_bed_seconds"] == 7.5 * 3600
        # Hypnogram should show sleeping, not in_bed
        assert len(cleaned) == 1
        assert cleaned[0].stage == SleepStageType.SLEEPING

    def test_detailed_plus_sleeping_wrapper_excludes_sleeping(self) -> None:
        """When detailed phases + sleeping wrapper coexist, sleeping is dropped."""
        stages = [
            SleepStateStage(
                stage=SleepStageType.SLEEPING,
                start_time=_dt("2026-04-10T22:00:00Z"),
                end_time=_dt("2026-04-11T06:00:00Z"),
            ),
            SleepStateStage(
                stage=SleepStageType.LIGHT,
                start_time=_dt("2026-04-10T22:10:00Z"),
                end_time=_dt("2026-04-10T23:00:00Z"),
            ),
            SleepStateStage(
                stage=SleepStageType.DEEP,
                start_time=_dt("2026-04-10T23:00:00Z"),
                end_time=_dt("2026-04-11T01:00:00Z"),
            ),
            SleepStateStage(
                stage=SleepStageType.REM,
                start_time=_dt("2026-04-11T01:00:00Z"),
                end_time=_dt("2026-04-11T02:00:00Z"),
            ),
        ]

        metrics, cleaned = _calculate_final_metrics(stages)

        # sleeping wrapper must NOT be counted
        assert metrics["sleeping_seconds"] == 0
        assert metrics["light_seconds"] == 50 * 60
        assert metrics["deep_seconds"] == 2 * 3600
        assert metrics["rem_seconds"] == 1 * 3600
        # Hypnogram should not contain sleeping
        stage_types = {s.stage for s in cleaned}
        assert SleepStageType.SLEEPING not in stage_types
        assert SleepStageType.IN_BED not in stage_types

    def test_detailed_plus_sleeping_plus_in_bed(self) -> None:
        """Full modern scenario: in_bed + sleeping wrapper + detailed phases."""
        stages = [
            SleepStateStage(
                stage=SleepStageType.IN_BED,
                start_time=_dt("2026-04-10T22:00:00Z"),
                end_time=_dt("2026-04-11T06:00:00Z"),
            ),
            SleepStateStage(
                stage=SleepStageType.SLEEPING,
                start_time=_dt("2026-04-10T22:00:00Z"),
                end_time=_dt("2026-04-11T06:00:00Z"),
            ),
            SleepStateStage(
                stage=SleepStageType.DEEP,
                start_time=_dt("2026-04-10T22:30:00Z"),
                end_time=_dt("2026-04-11T00:00:00Z"),
            ),
            SleepStateStage(
                stage=SleepStageType.LIGHT,
                start_time=_dt("2026-04-11T00:00:00Z"),
                end_time=_dt("2026-04-11T02:00:00Z"),
            ),
        ]

        metrics, cleaned = _calculate_final_metrics(stages)

        # Only detailed phases should be counted
        assert metrics["sleeping_seconds"] == 0
        assert metrics["deep_seconds"] == 1.5 * 3600
        assert metrics["light_seconds"] == 2 * 3600
        # in_bed still calculated from original intervals
        assert metrics["in_bed_seconds"] == 8 * 3600
        # Hypnogram: only deep + light
        stage_types = {s.stage for s in cleaned}
        assert stage_types == {SleepStageType.DEEP, SleepStageType.LIGHT}


class TestFinishSleep:
    """Tests for finish_sleep with different stage compositions."""

    def test_finish_sleep_with_sleeping_stages(self, mocker: MockerFixture, db: Session) -> None:
        """Finish sleep with old-style 'sleeping' data should set correct totals."""
        mocker.patch("app.services.sdk.sleep_service.delete_sleep_state", autospec=True)
        mock_event_service = mocker.patch("app.services.sdk.sleep_service.event_record_service", autospec=True)
        user_id = str(uuid4())
        mock_record = EventRecord()
        mock_record.id = uuid4()
        mock_event_service.create.return_value = mock_record
        mock_event_service.find_adjacent_sleep_records.return_value = []

        state = SleepState(
            uuid=str(uuid4()),
            source_name="Apple Watch",
            device_model="Watch3,3",
            provider="apple",
            start_time=_dt("2026-03-15T23:00:00Z"),
            end_time=_dt("2026-03-16T01:30:00Z"),
            last_start_timestamp=_dt("2026-03-16T00:47:00Z"),
            last_end_timestamp=_dt("2026-03-16T01:30:00Z"),
            sleeping_seconds=8760.0,
            stages=[
                SleepStateStage(
                    stage=SleepStageType.SLEEPING,
                    start_time=_dt("2026-03-15T23:00:00Z"),
                    end_time=_dt("2026-03-15T23:50:00Z"),
                ),
                SleepStateStage(
                    stage=SleepStageType.SLEEPING,
                    start_time=_dt("2026-03-15T23:52:00Z"),
                    end_time=_dt("2026-03-16T00:45:00Z"),
                ),
                SleepStateStage(
                    stage=SleepStageType.SLEEPING,
                    start_time=_dt("2026-03-16T00:47:00Z"),
                    end_time=_dt("2026-03-16T01:30:00Z"),
                ),
            ],
        )

        finish_sleep(db, user_id, state)

        # Verify create was called
        mock_event_service.create.assert_called_once()
        mock_event_service.create_detail.assert_called_once()

        # Check the detail payload
        detail_call = mock_event_service.create_detail.call_args
        detail = detail_call[0][1]  # second positional arg

        # Total duration should include sleeping time
        assert detail.sleep_total_duration_minutes > 0
        # No breakdown available, so the stages are unreported
        assert detail.sleep_deep_minutes is None
        assert detail.sleep_rem_minutes is None
        assert detail.sleep_light_minutes is None
        assert detail.sleep_awake_minutes is None
        # Stages should be present
        assert detail.sleep_stages is not None
        assert len(detail.sleep_stages) == 3
        assert all(s.stage == SleepStageType.SLEEPING for s in detail.sleep_stages)

    def test_finish_sleep_with_detailed_stages(self, mocker: MockerFixture, db: Session) -> None:
        """Finish sleep with detailed stages should set deep/rem/light correctly."""
        mocker.patch("app.services.sdk.sleep_service.delete_sleep_state", autospec=True)
        mock_event_service = mocker.patch("app.services.sdk.sleep_service.event_record_service", autospec=True)
        user_id = str(uuid4())
        mock_record = EventRecord()
        mock_record.id = uuid4()
        mock_event_service.create.return_value = mock_record
        mock_event_service.find_adjacent_sleep_records.return_value = []

        state = SleepState(
            uuid=str(uuid4()),
            source_name="Apple Watch",
            device_model="Watch7,1",
            provider="apple",
            start_time=_dt("2026-03-10T22:15:00Z"),
            end_time=_dt("2026-03-11T02:30:00Z"),
            last_start_timestamp=_dt("2026-03-11T01:25:00Z"),
            last_end_timestamp=_dt("2026-03-11T02:30:00Z"),
            light_seconds=2700.0,  # 45 min
            deep_seconds=9300.0,  # 155 min
            rem_seconds=2700.0,  # 45 min
            awake_seconds=600.0,  # 10 min
            stages=[
                SleepStateStage(
                    stage=SleepStageType.LIGHT,
                    start_time=_dt("2026-03-10T22:15:00Z"),
                    end_time=_dt("2026-03-10T23:00:00Z"),
                ),
                SleepStateStage(
                    stage=SleepStageType.DEEP,
                    start_time=_dt("2026-03-10T23:00:00Z"),
                    end_time=_dt("2026-03-11T00:30:00Z"),
                ),
                SleepStateStage(
                    stage=SleepStageType.REM,
                    start_time=_dt("2026-03-11T00:30:00Z"),
                    end_time=_dt("2026-03-11T01:15:00Z"),
                ),
                SleepStateStage(
                    stage=SleepStageType.AWAKE,
                    start_time=_dt("2026-03-11T01:15:00Z"),
                    end_time=_dt("2026-03-11T01:25:00Z"),
                ),
                SleepStateStage(
                    stage=SleepStageType.DEEP,
                    start_time=_dt("2026-03-11T01:25:00Z"),
                    end_time=_dt("2026-03-11T02:30:00Z"),
                ),
            ],
        )

        finish_sleep(db, user_id, state)

        detail = mock_event_service.create_detail.call_args[0][1]

        assert detail.sleep_deep_minutes == 155
        assert detail.sleep_light_minutes == 45
        assert detail.sleep_rem_minutes == 45
        assert detail.sleep_awake_minutes == 10
        assert detail.sleep_total_duration_minutes == 245  # light+deep+rem (no sleeping)


def _stage(stage: SleepStageType, start: str, end: str) -> SleepStateStage:
    return SleepStateStage(stage=stage, start_time=_dt(start), end_time=_dt(end))


class TestFinishSleepUnreportedStages:
    """Phases a source did not measure are saved as None; measured zeros stay 0."""

    @staticmethod
    def _finish(db: Session, stages: list[SleepStateStage]) -> EventRecordDetailCreate:
        with (
            patch("app.services.sdk.sleep_service.event_record_service", autospec=True) as mock_event_service,
            patch("app.services.sdk.sleep_service.delete_sleep_state", autospec=True),
        ):
            mock_event_service.create.return_value = EventRecord(id=uuid4())
            mock_event_service.find_adjacent_sleep_records.return_value = []
            state = SleepState(
                uuid=str(uuid4()),
                source_name="iPhone",
                provider="apple",
                start_time=stages[0].start_time,
                end_time=stages[-1].end_time,
                last_start_timestamp=stages[-1].start_time,
                last_end_timestamp=stages[-1].end_time,
                stages=stages,
            )
            finish_sleep(db, str(uuid4()), state)
            return mock_event_service.create_detail.call_args[0][1]

    def test_only_in_bed_leaves_all_stages_none(self, db: Session) -> None:
        detail = self._finish(db, [_stage(SleepStageType.IN_BED, "2026-03-15T23:00:00Z", "2026-03-16T07:00:00Z")])

        assert detail.sleep_total_duration_minutes == 480
        assert detail.sleep_deep_minutes is None
        assert detail.sleep_light_minutes is None
        assert detail.sleep_rem_minutes is None
        assert detail.sleep_awake_minutes is None

    def test_sleeping_and_awake_keep_awake_minutes(self, db: Session) -> None:
        detail = self._finish(
            db,
            [
                _stage(SleepStageType.SLEEPING, "2026-03-15T23:00:00Z", "2026-03-16T02:00:00Z"),
                _stage(SleepStageType.AWAKE, "2026-03-16T02:00:00Z", "2026-03-16T02:20:00Z"),
                _stage(SleepStageType.SLEEPING, "2026-03-16T02:20:00Z", "2026-03-16T06:00:00Z"),
            ],
        )

        assert detail.sleep_awake_minutes == 20
        assert detail.sleep_deep_minutes is None
        assert detail.sleep_light_minutes is None
        assert detail.sleep_rem_minutes is None

    def test_detailed_stages_without_rem_or_awake_report_zero(self, db: Session) -> None:
        detail = self._finish(
            db,
            [
                _stage(SleepStageType.LIGHT, "2026-03-15T23:00:00Z", "2026-03-16T01:00:00Z"),
                _stage(SleepStageType.DEEP, "2026-03-16T01:00:00Z", "2026-03-16T02:00:00Z"),
            ],
        )

        assert detail.sleep_light_minutes == 120
        assert detail.sleep_deep_minutes == 60
        assert detail.sleep_rem_minutes == 0
        assert detail.sleep_awake_minutes == 0


class TestHandleSleepDataIntegration:
    """Integration tests for handle_sleep_data with real payload structures."""

    def test_handle_real_payload_sleeping_stages(self, mocker: MockerFixture, db: Session) -> None:
        """Process a synthetic payload with in_bed + sleeping stages.

        Modeled after older Apple Watch pattern:
        - 3 sleeping segments (Watch3,3)
        - 1 in_bed segment (iPhone15,2)
        All within gap threshold → single session.
        """
        mock_redis_func = mocker.patch("app.services.sdk.sleep_service.get_redis_client", autospec=True)
        mock_event_service = mocker.patch("app.services.sdk.sleep_service.event_record_service", autospec=True)
        mock_finalize = mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        user_id = str(uuid4())

        mock_redis = MagicMock(spec=redis.Redis)
        mock_redis.get.return_value = None  # No existing state
        mock_redis_func.return_value = mock_redis

        mock_record = EventRecord()
        mock_record.id = uuid4()
        mock_event_service.create.return_value = mock_record
        mock_event_service.find_adjacent_sleep_records.return_value = []

        request = SyncRequest.model_validate(OLD_WATCH_PAYLOAD)

        handle_sleep_data(db, request, user_id)

        # Sleep state should be saved to Redis (session not yet finalized —
        # that happens via the dispatched finalize_stale_sleeps task)
        assert mock_redis.hset.called

        # The finalize task should be dispatched
        mock_finalize.send_task.assert_called_once()

        # Verify saved state: grab the last hset() call's value
        last_set_call = mock_redis.hset.call_args_list[-1]
        state_json = last_set_call[0][2]  # third positional arg
        state = SleepState.model_validate_json(state_json)

        # sleeping_seconds should be populated, NOT deep_seconds
        assert state.sleeping_seconds > 0
        assert state.deep_seconds == 0
        assert state.light_seconds == 0
        assert state.rem_seconds == 0

        # All entries are within the gap threshold so they merge into one session.
        sleeping_stages = [s for s in state.stages if s.stage == SleepStageType.SLEEPING]
        in_bed_stages = [s for s in state.stages if s.stage == SleepStageType.IN_BED]
        assert len(sleeping_stages) >= 1
        assert len(in_bed_stages) == 1

    def test_handle_detailed_stages_payload(self, mocker: MockerFixture, db: Session) -> None:
        """Process a modern payload with detailed sleep stages."""
        mock_redis_func = mocker.patch("app.services.sdk.sleep_service.get_redis_client", autospec=True)
        mock_event_service = mocker.patch("app.services.sdk.sleep_service.event_record_service", autospec=True)
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        user_id = str(uuid4())

        mock_redis = MagicMock(spec=redis.Redis)
        mock_redis.get.return_value = None
        mock_redis_func.return_value = mock_redis

        mock_record = EventRecord()
        mock_record.id = uuid4()
        mock_event_service.create.return_value = mock_record
        mock_event_service.find_adjacent_sleep_records.return_value = []

        request = SyncRequest.model_validate(DETAILED_STAGES_PAYLOAD)

        handle_sleep_data(db, request, user_id)

        # Verify saved state
        last_set_call = mock_redis.hset.call_args_list[-1]
        state = SleepState.model_validate_json(last_set_call[0][2])

        assert state.sleeping_seconds == 0
        assert state.deep_seconds > 0
        assert state.light_seconds > 0
        assert state.rem_seconds > 0
        assert state.awake_seconds > 0

        # Verify stage types
        stage_types = {s.stage for s in state.stages}
        assert SleepStageType.DEEP in stage_types
        assert SleepStageType.LIGHT in stage_types
        assert SleepStageType.REM in stage_types
        assert SleepStageType.AWAKE in stage_types

    def test_third_party_writer_gets_its_own_session(self, mocker: MockerFixture, db: Session) -> None:
        """Oura writing to HealthKit overlaps the Watch's night but must not join its session (#720)."""
        mock_redis_func = mocker.patch("app.services.sdk.sleep_service.get_redis_client", autospec=True)
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        mock_redis = MagicMock(spec=redis.Redis)
        mock_redis.get.return_value = None
        mock_redis_func.return_value = mock_redis

        watch = {"name": "Watch", "bundleIdentifier": "com.apple.health.11111111"}
        iphone = {"name": "iPhone", "bundleIdentifier": "com.apple.health.22222222"}
        oura = {"name": "Oura", "bundleIdentifier": "com.ouraring.oura"}
        payload = {
            "provider": "apple",
            "sdkVersion": "1.0.0",
            "syncTimestamp": "2026-03-25T08:00:00Z",
            "data": {
                "records": [],
                "workouts": [],
                "sleep": [
                    {
                        "id": "I1",
                        "stage": "in_bed",
                        "startDate": "2026-03-24T22:00:00Z",
                        "endDate": "2026-03-25T06:00:00Z",
                        "source": iphone,
                    },
                    {
                        "id": "W1",
                        "stage": "deep",
                        "startDate": "2026-03-24T22:03:00Z",
                        "endDate": "2026-03-25T01:33:00Z",
                        "source": watch,
                    },
                    {
                        "id": "O1",
                        "stage": "light",
                        "startDate": "2026-03-24T22:01:00Z",
                        "endDate": "2026-03-25T05:31:00Z",
                        "source": oura,
                    },
                ],
            },
        }

        with patch("app.services.sdk.sleep_service.finish_sleep", autospec=True) as mock_finish:
            handle_sleep_data(db, SyncRequest.model_validate(payload), str(uuid4()))

        finished = {call[0][2].source_app_id: call[0][2] for call in mock_finish.call_args_list}
        assert set(finished) == {"com.apple.health.22222222", "com.ouraring.oura"}
        assert {s.stage for s in finished["com.apple.health.22222222"].stages} == {
            SleepStageType.IN_BED,
            SleepStageType.DEEP,
        }
        assert [s.stage for s in finished["com.ouraring.oura"].stages] == [SleepStageType.LIGHT]


class TestSDKSyncEndpointSleep:
    """Test the /sdk/users/{user_id}/sync endpoint with sleep payloads."""

    def test_sync_endpoint_accepts_sleeping_stage(
        self,
        client: MagicMock,
        db: Session,
    ) -> None:
        """Endpoint should validate payload with 'sleeping' stage (older Apple Watch)."""
        user_id = str(uuid4())
        token = create_access_token(subject=user_id, scope="sdk", app_id="test_app")

        with patch("app.api.routes.v1.sdk_sync.process_sdk_upload", autospec=True) as mock_task:
            mock_task.delay.return_value = None

            response = client.post(
                "/api/v1/sdk/users/" + user_id + "/sync/",
                headers={"Authorization": f"Bearer {token}"},
                json=OLD_WATCH_PAYLOAD,
            )

        assert response.status_code == 202
        data = response.json()
        assert data["status_code"] == 202
        mock_task.delay.assert_called_once()

    def test_sync_endpoint_accepts_detailed_stages(
        self,
        client: MagicMock,
        db: Session,
    ) -> None:
        """Endpoint should validate payload with detailed sleep stages."""
        user_id = str(uuid4())
        token = create_access_token(subject=user_id, scope="sdk", app_id="test_app")

        with patch("app.api.routes.v1.sdk_sync.process_sdk_upload", autospec=True) as mock_task:
            mock_task.delay.return_value = None

            response = client.post(
                "/api/v1/sdk/users/" + user_id + "/sync/",
                headers={"Authorization": f"Bearer {token}"},
                json=DETAILED_STAGES_PAYLOAD,
            )

        assert response.status_code == 202
        data = response.json()
        assert data["status_code"] == 202


class TestNoIntermediateRedisSaves:
    """Regression test: Redis state must only be saved once per batch, not per stage.

    Previously, save_sleep_state was called inside the per-stage loop, exposing
    partially-accumulated intermediate states to the concurrent finalize_stale_sleeps
    task.  That task could read a partial state, decide it was stale, and finalize it
    — producing a duplicate (subset) sleep record.  Moving the save outside the loop
    prevents this race condition.
    """

    def test_redis_set_called_once_per_batch(self, mocker: MockerFixture, db: Session) -> None:
        """Redis .set() should be called exactly once after processing all stages."""
        mock_redis_func = mocker.patch("app.services.sdk.sleep_service.get_redis_client", autospec=True)
        mock_event_service = mocker.patch("app.services.sdk.sleep_service.event_record_service", autospec=True)
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        user_id = str(uuid4())

        mock_redis = MagicMock(spec=redis.Redis)
        mock_redis.get.return_value = None
        mock_redis_func.return_value = mock_redis

        mock_record = EventRecord()
        mock_record.id = uuid4()
        mock_event_service.create.return_value = mock_record
        mock_event_service.find_adjacent_sleep_records.return_value = []

        request = SyncRequest.model_validate(DETAILED_STAGES_PAYLOAD)

        handle_sleep_data(db, request, user_id)

        # Count how many times set() was called (each call = one Redis state save).
        # With the fix, this should be exactly 1 — after the loop finishes.
        # Before the fix, it was called once per stage (9 times for this payload).
        set_calls = mock_redis.hset.call_args_list
        assert len(set_calls) == 1, (
            f"Expected exactly 1 Redis save per batch, got {len(set_calls)}. "
            "Intermediate saves expose partial state to finalize_stale_sleeps."
        )

        # Verify the single saved state contains ALL stages from the payload
        state = SleepState.model_validate_json(set_calls[0][0][2])
        # The payload has 9 stages; in_bed is included but counted under in_bed_seconds
        assert len(state.stages) >= 8  # at least the 8 watch stages + 1 in_bed


class TestReadyToFinish:
    """A session closes after the end gap, and one with Apple Watch sleep also once its writer's uploads stop."""

    NOW = _dt("2026-04-18T09:00:00Z")
    WATCH = {"appId": "com.apple.health.FA11388E", "deviceType": "watch", "deviceModel": "Watch7,1"}
    IPHONE = {"appId": "com.apple.health.81F2A6D0", "deviceType": "phone", "deviceModel": "iPhone15,2"}
    OURA = {"appId": "com.ouraring.oura", "deviceType": "phone", "deviceModel": "iPhone15,2"}

    def _state(
        self, ended_ago: int, received_ago: int | None, watch_sleep: bool = True, now: datetime = NOW
    ) -> SleepState:
        end = now - timedelta(minutes=ended_ago)
        return SleepState(
            uuid=str(uuid4()),
            source_name="Apple Watch",
            source_app_id=self.WATCH["appId"],
            provider="apple",
            start_time=end - timedelta(hours=7),
            end_time=end,
            last_start_timestamp=end - timedelta(minutes=10),
            last_end_timestamp=end,
            last_received_at=None if received_ago is None else now - timedelta(minutes=received_ago),
            has_apple_watch_sleep=watch_sleep,
        )

    def _payload(self, samples: list[tuple[str, str, str, dict]]) -> SyncRequest:
        """One upload of (stage, start, end, source) samples."""
        return SyncRequest.model_validate(
            {
                "provider": "apple",
                "sdkVersion": "0.15.0",
                "syncTimestamp": "2026-04-18T08:00:00Z",
                "data": {
                    "sleep": [
                        {"id": str(uuid4()), "stage": stage, "startDate": start, "endDate": end, "source": source}
                        for stage, start, end, source in samples
                    ]
                },
            }
        )

    def _upload(self, mock_redis_func: MagicMock, samples: list[tuple[str, str, str, dict]]) -> dict[str, SleepState]:
        """Handle one upload and return the states it saved, by writer field."""
        with (
            patch("app.services.sdk.sleep_service.finish_sleep", autospec=True),
            patch("app.services.sdk.sleep_service.celery_app", autospec=True),
        ):
            handle_sleep_data(MagicMock(spec=Session), self._payload(samples), str(uuid4()))
        return {
            c.args[1]: SleepState.model_validate_json(c.args[2])
            for c in mock_redis_func.return_value.hset.call_args_list
        }

    def test_any_session_closes_after_the_end_gap(self) -> None:
        assert is_ready_to_finish(self._state(ended_ago=120, received_ago=0, watch_sleep=False), self.NOW)

    def test_an_apple_watch_session_closes_after_a_quiet_period(self) -> None:
        assert is_ready_to_finish(self._state(ended_ago=40, received_ago=15), self.NOW)

    def test_an_apple_watch_session_stays_open_while_uploads_arrive(self) -> None:
        assert not is_ready_to_finish(self._state(ended_ago=40, received_ago=5), self.NOW)

    def test_a_session_without_apple_watch_sleep_waits_for_the_end_gap(self) -> None:
        assert not is_ready_to_finish(self._state(ended_ago=40, received_ago=30, watch_sleep=False), self.NOW)

    def test_a_state_without_an_upload_time_waits_for_the_end_gap(self) -> None:
        assert not is_ready_to_finish(self._state(ended_ago=40, received_ago=None), self.NOW)

    def test_an_upload_records_when_it_arrived(self, mocker: MockerFixture) -> None:
        mock_redis_func = mocker.patch("app.services.sdk.sleep_service.get_redis_client", autospec=True)
        mock_redis_func.return_value = MagicMock(spec=redis.Redis)
        mock_redis_func.return_value.get.return_value = None
        before = datetime.now(timezone.utc)

        saved = self._upload(mock_redis_func, [("light", "2026-04-18T01:00:00Z", "2026-04-18T02:00:00Z", self.WATCH)])[
            "apple:apple"
        ]

        assert saved.last_received_at is not None
        assert saved.last_received_at >= before

    def test_a_fresh_watch_upload_stays_open(self, mocker: MockerFixture) -> None:
        """The quiet period starts at the upload, so the night is not closed in the same call."""
        mock_redis_func = mocker.patch("app.services.sdk.sleep_service.get_redis_client", autospec=True)
        mock_finish_sleep = mocker.patch("app.services.sdk.sleep_service.finish_sleep", autospec=True)
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        mock_redis_func.return_value = MagicMock(spec=redis.Redis)
        mock_redis_func.return_value.get.return_value = None
        woke_up = datetime.now(timezone.utc) - timedelta(minutes=10)
        sample = ("light", (woke_up - timedelta(hours=1)).isoformat(), woke_up.isoformat(), self.WATCH)

        handle_sleep_data(MagicMock(spec=Session), self._payload([sample]), str(uuid4()))

        mock_finish_sleep.assert_not_called()

    def test_watch_sleep_counts_in_a_session_the_iphone_opened(self, mocker: MockerFixture) -> None:
        mock_redis_func = mocker.patch("app.services.sdk.sleep_service.get_redis_client", autospec=True)
        mock_redis_func.return_value = MagicMock(spec=redis.Redis)
        mock_redis_func.return_value.get.return_value = None

        saved = self._upload(
            mock_redis_func,
            [
                ("in_bed", "2026-04-18T00:30:00Z", "2026-04-18T07:00:00Z", self.IPHONE),
                ("light", "2026-04-18T01:00:00Z", "2026-04-18T02:00:00Z", self.WATCH),
            ],
        )["apple:apple"]

        assert saved.device_type == DeviceType.PHONE
        assert saved.has_apple_watch_sleep

    def test_watch_sleep_marks_only_the_apple_session(self, mocker: MockerFixture) -> None:
        mock_redis_func = mocker.patch("app.services.sdk.sleep_service.get_redis_client", autospec=True)
        mock_redis_func.return_value = MagicMock(spec=redis.Redis)
        mock_redis_func.return_value.get.return_value = None

        saved = self._upload(
            mock_redis_func,
            [
                ("light", "2026-04-18T01:00:00Z", "2026-04-18T02:00:00Z", self.WATCH),
                ("light", "2026-04-18T01:05:00Z", "2026-04-18T02:00:00Z", self.OURA),
            ],
        )

        assert saved["apple:apple"].has_apple_watch_sleep
        assert not saved["apple:com.ouraring.oura"].has_apple_watch_sleep

    def test_another_apps_upload_does_not_extend_the_watch_quiet_period(self, mocker: MockerFixture) -> None:
        mock_redis_func = mocker.patch("app.services.sdk.sleep_service.get_redis_client", autospec=True)
        mock_finish_sleep = mocker.patch("app.services.sdk.sleep_service.finish_sleep", autospec=True)
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        now = datetime.now(timezone.utc)
        watch_state = self._state(ended_ago=40, received_ago=20, now=now)
        woke_up = watch_state.end_time
        mock_redis_func.return_value = MagicMock(spec=redis.Redis)
        mock_redis_func.return_value.get.return_value = None
        mock_redis_func.return_value.hgetall.return_value = {"apple:apple": watch_state.model_dump_json()}
        sample = ("light", (woke_up - timedelta(hours=1)).isoformat(), woke_up.isoformat(), self.OURA)

        handle_sleep_data(MagicMock(spec=Session), self._payload([sample]), str(uuid4()))

        finished = [c.args[2] for c in mock_finish_sleep.call_args_list]
        assert [state.source_app_id for state in finished] == [self.WATCH["appId"]]
        assert finished[0].last_received_at == watch_state.last_received_at

    def test_an_upload_without_usable_sleep_keeps_the_upload_time(self, mocker: MockerFixture) -> None:
        mock_redis_func = mocker.patch("app.services.sdk.sleep_service.get_redis_client", autospec=True)
        state = self._state(ended_ago=40, received_ago=30)
        mock_redis_func.return_value = MagicMock(spec=redis.Redis)
        mock_redis_func.return_value.get.return_value = None
        mock_redis_func.return_value.hgetall.return_value = {"apple:apple": state.model_dump_json()}

        saved = self._upload(mock_redis_func, [("napping", "2026-04-18T08:30:00Z", "2026-04-18T08:40:00Z", self.WATCH)])

        assert saved["apple:apple"].last_received_at == state.last_received_at


class TestHistoricalBulkUploadMerging:
    """Regression tests: consecutive payloads for the same night must produce
    a single merged DB record rather than one record per payload.

    Root cause: Apple sends one night's sleep as many small consecutive payloads
    (each ending where the next begins).  When uploaded hours after recording the
    synchronous stale-check fires on every payload (now - end_time >> 2 h),
    immediately finalizing each payload as its own separate session.

    The fix: finish_sleep() queries for an adjacent existing record and merges
    instead of always inserting.  Combined with the per-user Redis lock that
    serializes concurrent tasks, this guarantees one DB record per night
    regardless of how many payloads Apple sends.
    """

    def test_second_payload_merges_with_adjacent_db_record(self, mocker: MockerFixture, db: Session) -> None:
        """When payload B arrives after payload A has already been finalized to the
        DB, finish_sleep should find the adjacent record, delete it and create a
        new merged record covering both sessions.

        Payload A: 23:00–01:00 (light + deep)
        Payload B: 01:00–06:00 (rem + light), chains directly onto A
        """
        mock_redis_func = mocker.patch("app.services.sdk.sleep_service.get_redis_client", autospec=True)
        mock_event_service = mocker.patch("app.services.sdk.sleep_service.event_record_service", autospec=True)
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)

        user_id = str(uuid4())

        payload_b = {
            "provider": "apple",
            "sdkVersion": "1.0.0",
            "syncTimestamp": "2026-03-23T08:00:01Z",
            "data": {
                "records": [],
                "workouts": [],
                "sleep": [
                    {
                        "id": "B003",
                        "stage": "rem",
                        "startDate": "2026-03-23T01:00:00Z",
                        "endDate": "2026-03-23T02:30:00Z",
                        "source": {"device_type": "watch", "device_model": "Watch7,9"},
                    },
                    {
                        "id": "B004",
                        "stage": "light",
                        "startDate": "2026-03-23T02:30:00Z",
                        "endDate": "2026-03-23T06:00:00Z",
                        "source": {"device_type": "watch", "device_model": "Watch7,9"},
                    },
                ],
            },
        }

        # Simulate the adjacent record that payload A already wrote to the DB
        mock_adjacent = EventRecord()
        mock_adjacent.id = uuid4()
        mock_adjacent.start_datetime = _dt("2026-03-22T23:00:00Z")
        mock_adjacent.end_datetime = _dt("2026-03-23T01:00:00Z")
        mock_adjacent.sleep_detail = SleepDetails(
            sleep_stages=[
                {"stage": "light", "start_time": "2026-03-22T23:00:00+00:00", "end_time": "2026-03-22T23:45:00+00:00"},
                {"stage": "deep", "start_time": "2026-03-22T23:45:00+00:00", "end_time": "2026-03-23T01:00:00+00:00"},
            ]
        )

        mock_redis = MagicMock(spec=redis.Redis)
        mock_redis.get.return_value = None  # No active Redis state for this user
        mock_redis_func.return_value = mock_redis

        mock_record = EventRecord()
        mock_record.id = uuid4()
        mock_event_service.create.return_value = mock_record
        mock_event_service.find_adjacent_sleep_records.return_value = [mock_adjacent]

        handle_sleep_data(db, SyncRequest.model_validate(payload_b), user_id)

        # find_adjacent_sleep_records must have been called to look for a matching record
        mock_event_service.find_adjacent_sleep_records.assert_called_once()

        # The old record must be deleted before the merged one is created
        mock_event_service.delete_merged_sleep_records.assert_called_once_with(db, [mock_adjacent])

        # A new (merged) record must be created
        mock_event_service.create.assert_called_once()
        created_record: EventRecordCreate = mock_event_service.create.call_args[0][1]

        # Merged window covers both A and B
        assert created_record.start_datetime <= _dt("2026-03-22T23:00:00Z")
        assert created_record.end_datetime >= _dt("2026-03-23T06:00:00Z")

        # Detail must contain stages from both payloads
        mock_event_service.create_detail.assert_called_once()
        created_detail: EventRecordDetailCreate = mock_event_service.create_detail.call_args[0][1]
        assert created_detail.sleep_stages is not None
        stage_types = {s.stage for s in created_detail.sleep_stages}
        assert SleepStageType.LIGHT in stage_types
        assert SleepStageType.DEEP in stage_types
        assert SleepStageType.REM in stage_types


class TestProviderSleepScore:
    """Samsung sends SleepType.SLEEP_SCORE as a `sleepScore` value on every sleep entry."""

    # Shaped like SamsungHealthManager.convertSleep output (UnifiedSleep.toMap)
    SAMSUNG_SOURCE = {
        "appId": "com.sec.android.app.shealth",
        "deviceId": "samsung-watch-1",
        "deviceName": "Galaxy Watch7",
        "deviceManufacturer": "Samsung",
        "deviceModel": "SM-L315F",
        "deviceType": "watch",
        "recordingMethod": None,
    }
    SAMSUNG_PAYLOAD = {
        "provider": "samsung",
        "sdkVersion": "1.0.0",
        "syncTimestamp": "2026-03-23T08:00:01Z",
        "data": {
            "records": [],
            "workouts": [],
            "sleep": [
                {
                    "id": "S1-s0-0",
                    "parentId": "S1",
                    "stage": "light",
                    "startDate": "2026-03-22T23:00:00Z",
                    "endDate": "2026-03-23T01:00:00Z",
                    "zoneOffset": "+01:00",
                    "source": SAMSUNG_SOURCE,
                    "values": [{"type": "sleepScore", "value": 82, "unit": "score"}],
                    "metadata": None,
                },
                {
                    "id": "S1-s0-1",
                    "parentId": "S1",
                    "stage": "deep",
                    "startDate": "2026-03-23T01:00:00Z",
                    "endDate": "2026-03-23T06:00:00Z",
                    "zoneOffset": "+01:00",
                    "source": SAMSUNG_SOURCE,
                    "values": [{"type": "sleepScore", "value": 82, "unit": "score"}],
                    "metadata": None,
                },
            ],
        },
    }

    @staticmethod
    def _state(provider: str, sleep_score: float | None) -> SleepState:
        return SleepState(
            uuid=str(uuid4()),
            source_name="Galaxy Watch",
            provider=provider,
            zone_offset="+01:00",
            start_time=_dt("2026-03-22T23:00:00Z"),
            end_time=_dt("2026-03-23T06:00:00Z"),
            last_start_timestamp=_dt("2026-03-23T01:00:00Z"),
            last_end_timestamp=_dt("2026-03-23T06:00:00Z"),
            sleep_score=sleep_score,
            stages=[
                SleepStateStage(
                    stage=SleepStageType.LIGHT,
                    start_time=_dt("2026-03-22T23:00:00Z"),
                    end_time=_dt("2026-03-23T06:00:00Z"),
                ),
            ],
        )

    def test_sleep_score_value_is_kept_in_state(self, mocker: MockerFixture, db: Session) -> None:
        mock_redis_func = mocker.patch("app.services.sdk.sleep_service.get_redis_client", autospec=True)
        mock_event_service = mocker.patch("app.services.sdk.sleep_service.event_record_service", autospec=True)
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        mock_redis = MagicMock(spec=redis.Redis)
        mock_redis.get.return_value = None
        mock_redis_func.return_value = mock_redis
        mock_event_service.find_adjacent_sleep_records.return_value = []

        with patch("app.services.sdk.sleep_service.finish_sleep", autospec=True) as mock_finish:
            handle_sleep_data(db, SyncRequest.model_validate(self.SAMSUNG_PAYLOAD), user_id=str(uuid4()))

        state = SleepState.model_validate_json(mock_redis.hset.call_args_list[-1][0][2])
        assert state.sleep_score == 82
        finished_state: SleepState = mock_finish.call_args[0][2]
        assert finished_state.sleep_score == 82

    def test_sleep_score_is_not_attached_to_other_provider_state(self, mocker: MockerFixture, db: Session) -> None:
        mock_redis_func = mocker.patch("app.services.sdk.sleep_service.get_redis_client", autospec=True)
        mock_event_service = mocker.patch("app.services.sdk.sleep_service.event_record_service", autospec=True)
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        mock_redis = MagicMock(spec=redis.Redis)
        mock_redis.get.return_value = None
        mock_redis.hgetall.return_value = {"apple:": self._state("apple", None).model_dump_json()}
        mock_redis_func.return_value = mock_redis
        mock_event_service.find_adjacent_sleep_records.return_value = []

        with patch("app.services.sdk.sleep_service.finish_sleep", autospec=True) as mock_finish:
            handle_sleep_data(db, SyncRequest.model_validate(self.SAMSUNG_PAYLOAD), user_id=str(uuid4()))

        finished = {call[0][2].provider: call[0][2] for call in mock_finish.call_args_list}
        assert finished["apple"].sleep_score is None
        assert finished["samsung"].sleep_score == 82

    def test_finish_sleep_saves_provider_sleep_score(self, mocker: MockerFixture, db: Session) -> None:
        mocker.patch("app.services.sdk.sleep_service.delete_sleep_state", autospec=True)
        mock_event_service = mocker.patch("app.services.sdk.sleep_service.event_record_service", autospec=True)
        mock_score_service = mocker.patch("app.services.sdk.sleep_service.health_score_service", autospec=True)
        user_id = str(uuid4())
        mock_record = EventRecord()
        mock_record.id = uuid4()
        mock_record.data_source_id = uuid4()
        mock_event_service.create.return_value = mock_record
        mock_event_service.find_adjacent_sleep_records.return_value = []

        finish_sleep(db, user_id, self._state("samsung", 82))

        mock_score_service.bulk_create.assert_called_once()
        [score] = mock_score_service.bulk_create.call_args[0][1]
        assert score.provider == ProviderName.SAMSUNG
        assert score.category == HealthScoreCategory.SLEEP
        assert score.value == 82
        assert score.event_record_id == mock_record.id
        assert score.data_source_id == mock_record.data_source_id
        assert score.recorded_at == _dt("2026-03-22T23:00:00Z")
        assert score.zone_offset == "+01:00"

    def test_finish_sleep_without_score_saves_none(self, mocker: MockerFixture, db: Session) -> None:
        mocker.patch("app.services.sdk.sleep_service.delete_sleep_state", autospec=True)
        mock_event_service = mocker.patch("app.services.sdk.sleep_service.event_record_service", autospec=True)
        mock_score_service = mocker.patch("app.services.sdk.sleep_service.health_score_service", autospec=True)
        mock_event_service.create.return_value = EventRecord(id=uuid4())
        mock_event_service.find_adjacent_sleep_records.return_value = []

        finish_sleep(db, str(uuid4()), self._state("apple", None))

        mock_score_service.bulk_create.assert_not_called()

    @pytest.mark.parametrize(("incoming", "expected"), [(None, 82), (91, 91)])
    def test_bridged_night_keeps_provider_score_unless_replaced(
        self, mocker: MockerFixture, db: Session, incoming: int | None, expected: int
    ) -> None:
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        user = UserFactory()
        for stage, start, end, score in (("rem", 6, 7, None), ("light", 1, 3, 82), ("deep", 4, 5, incoming)):
            sample = {
                "id": stage,
                "stage": stage,
                "startDate": f"2026-03-23T{start:02}:00:00Z",
                "endDate": f"2026-03-23T{end:02}:00:00Z",
                "source": self.SAMSUNG_SOURCE,
                "zoneOffset": "+01:00",
                "values": [{"type": "sleepScore", "value": score, "unit": "score"}] if score is not None else [],
            }
            payload = {**self.SAMSUNG_PAYLOAD, "data": {"records": [], "workouts": [], "sleep": [sample]}}
            handle_sleep_data(db, SyncRequest.model_validate(payload), str(user.id))

        [session] = _sleep_sessions(db, user)
        saved = db.query(HealthScore).filter_by(user_id=user.id, provider=ProviderName.SAMSUNG).one()
        assert saved.event_record_id == session.id
        assert saved.value == expected
        assert saved.zone_offset == "+01:00"

    def test_samsung_sleep_score_is_persisted(self, mocker: MockerFixture, db: Session) -> None:
        """End to end against the DB: a historical Samsung night lands as a session with its sleep score."""
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        user = UserFactory()

        handle_sleep_data(db, SyncRequest.model_validate(self.SAMSUNG_PAYLOAD), str(user.id))

        scores = db.query(HealthScore).filter(HealthScore.user_id == user.id).all()
        samsung_scores = [s for s in scores if s.provider == ProviderName.SAMSUNG]
        assert len(samsung_scores) == 1
        score = samsung_scores[0]
        assert score.category == HealthScoreCategory.SLEEP
        assert score.value == 82
        assert score.zone_offset == "+01:00"
        session = db.get(EventRecord, score.event_record_id)
        assert session is not None
        assert session.category == "sleep"


class TestDropLeadingAwake:
    """Awake only counts once sleep has begun — decided on the whole night, not per upload."""

    def test_awake_before_first_sleep_stage_is_dropped(self) -> None:
        stages = _stages(
            ("light", "2026-03-23T03:40:00Z", "2026-03-23T05:00:00Z"),
            ("awake", "2026-03-23T03:00:00Z", "2026-03-23T03:40:00Z"),
        )

        assert [s.stage for s in _drop_leading_awake(stages)] == [SleepStageType.LIGHT]

    def test_awake_kept_when_the_stored_night_starts_at_it(self) -> None:
        """Awake the stored record already counted survives a later merge."""
        stages = _stages(
            ("awake", "2026-03-22T23:00:00Z", "2026-03-22T23:30:00Z"),
            ("light", "2026-03-22T23:30:00Z", "2026-03-23T03:00:00Z"),
            ("light", "2026-03-23T03:00:00Z", "2026-03-23T07:00:00Z"),
        )

        assert _drop_leading_awake(stages, protect_from=_dt("2026-03-22T23:00:00Z")) == stages

    def test_stages_from_the_first_sleep_stage_keep_their_order(self) -> None:
        """Awake that starts with in_bed or follows sleep is kept, and ties keep the upload's order."""
        stages = _stages(
            ("awake", "2026-03-22T23:00:00Z", "2026-03-22T23:30:00Z"),
            ("in_bed", "2026-03-22T23:00:00Z", "2026-03-23T07:00:00Z"),
            ("light", "2026-03-22T23:30:00Z", "2026-03-23T03:00:00Z"),
            ("awake", "2026-03-23T03:00:00Z", "2026-03-23T03:40:00Z"),
            ("light", "2026-03-23T03:00:00Z", "2026-03-23T05:00:00Z"),
        )

        kept = _drop_leading_awake(stages)

        assert kept == stages
        metrics, _ = _calculate_final_metrics(kept)
        assert metrics["awake_seconds"] == 70 * 60


class TestHasSleepStage:
    """The state remembers whether the night has begun, so samples don't rescan its stages."""

    @pytest.mark.parametrize(("stage", "expected"), [("light", True), ("in_bed", True), ("awake", False)])
    def test_state_saved_without_the_flag_derives_it_from_its_stages(self, stage: str, expected: bool) -> None:
        saved = {
            "uuid": "s1",
            "start_time": "2026-03-23T03:00:00Z",
            "end_time": "2026-03-23T03:40:00Z",
            "last_start_timestamp": "2026-03-23T03:00:00Z",
            "last_end_timestamp": "2026-03-23T03:40:00Z",
            "stages": [{"stage": stage, "start_time": "2026-03-23T03:00:00Z", "end_time": "2026-03-23T03:40:00Z"}],
        }

        assert SleepState.model_validate(saved).has_sleep_stage is expected

    def test_first_sleep_stage_sets_the_flag(self, db: Session) -> None:
        user_id = str(uuid4())
        state = _create_new_sleep_state(_dt("2026-03-23T03:00:00Z"), _dt("2026-03-23T03:40:00Z"), provider="apple")

        state = _apply_transition(
            db, user_id, state, SleepPhase.AWAKE, _dt("2026-03-23T03:00:00Z"), _dt("2026-03-23T03:40:00Z"), "apple"
        )
        assert state.has_sleep_stage is False

        state = _apply_transition(
            db,
            user_id,
            state,
            SleepPhase.ASLEEP_LIGHT,
            _dt("2026-03-23T03:40:00Z"),
            _dt("2026-03-23T05:00:00Z"),
            "apple",
        )
        assert state.has_sleep_stage is True


class TestSplitNightStartingWithAwake:
    """A night split across uploads keeps the awakening that opens the later upload."""

    NIGHT_START = (
        ("N1", "light", "2026-03-22T23:00:00Z", "2026-03-23T02:00:00Z"),
        ("N2", "deep", "2026-03-23T02:00:00Z", "2026-03-23T03:00:00Z"),
    )
    # The second upload of the night starts at 03:00 with 40 minutes of awake.
    AWAKENING = (("N3", "awake", "2026-03-23T03:00:00Z", "2026-03-23T03:40:00Z"),)
    NIGHT_END = (
        ("N4", "light", "2026-03-23T03:40:00Z", "2026-03-23T05:00:00Z"),
        ("N5", "rem", "2026-03-23T05:00:00Z", "2026-03-23T07:00:00Z"),
    )

    def test_split_night_stores_one_session_with_its_awakening(self, mocker: MockerFixture, db: Session) -> None:
        """Two historical uploads of one night land as a single session that keeps the awake gap."""
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        user = UserFactory()

        handle_sleep_data(db, _sleep_request(*self.NIGHT_START), str(user.id))
        handle_sleep_data(db, _sleep_request(*self.AWAKENING, *self.NIGHT_END), str(user.id))

        sessions = _sleep_sessions(db, user)
        assert len(sessions) == 1
        session = sessions[0]
        assert session.start_datetime == _dt("2026-03-22T23:00:00Z")
        assert session.end_datetime == _dt("2026-03-23T07:00:00Z")
        assert session.sleep_detail is not None
        assert session.sleep_detail.sleep_awake_minutes == 40
        # light 3h + deep 1h (first upload) + light 1h20 + rem 2h (second upload)
        assert session.sleep_detail.sleep_total_duration_minutes == 440

    def test_awake_only_upload_from_another_device_keeps_the_stored_source(
        self, mocker: MockerFixture, db: Session
    ) -> None:
        """An awake-only upload relayed by the iPhone must not refile the Watch night under the iPhone."""
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        user = UserFactory()
        iphone = {"name": "iPhone", "device_type": "phone", "device_model": "iPhone15,2"}

        handle_sleep_data(db, _sleep_request(*self.NIGHT_START), str(user.id))
        handle_sleep_data(db, _sleep_request(*self.AWAKENING, source=iphone), str(user.id))

        sources = db.query(DataSource).filter(DataSource.user_id == user.id).all()
        assert len(sources) == 1
        watch_source = sources[0]
        assert watch_source.device_model == "Watch7,1"
        assert watch_source.device_type == "watch"
        assert watch_source.original_source_name == "Apple Watch"

        merged = _sleep_sessions(db, user)
        assert len(merged) == 1
        assert merged[0].data_source_id == watch_source.id
        assert merged[0].source_name == "Apple Watch"

        handle_sleep_data(db, _sleep_request(*self.NIGHT_END), str(user.id))

        sessions = _sleep_sessions(db, user)
        assert len(sessions) == 1
        session = sessions[0]
        assert session.source_name == "Apple Watch"
        assert session.start_datetime == _dt("2026-03-22T23:00:00Z")
        assert session.end_datetime == _dt("2026-03-23T07:00:00Z")
        assert session.sleep_detail is not None
        assert session.sleep_detail.sleep_awake_minutes == 40
        assert session.sleep_detail.sleep_total_duration_minutes == 440


class TestMergedNightBoundaries:
    """Merging must not widen the night or trim awake the stored record already counted."""

    NIGHT = (("M1", "light", "2026-03-22T23:00:00Z", "2026-03-23T07:00:00Z"),)

    def test_leading_awake_does_not_bridge_a_nap_into_the_night(self, mocker: MockerFixture, db: Session) -> None:
        """A nap that opens with awake stays a session of its own."""
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        user = UserFactory()

        handle_sleep_data(db, _sleep_request(*self.NIGHT), str(user.id))
        handle_sleep_data(
            db, _sleep_request(("M2", "awake", "2026-03-23T08:30:00Z", "2026-03-23T08:35:00Z")), str(user.id)
        )
        handle_sleep_data(
            db, _sleep_request(("M3", "light", "2026-03-23T10:00:00Z", "2026-03-23T10:40:00Z")), str(user.id)
        )

        sessions = sorted(_sleep_sessions(db, user), key=lambda record: record.start_datetime)
        assert len(sessions) == 2
        assert sessions[0].start_datetime == _dt("2026-03-22T23:00:00Z")
        assert sessions[0].end_datetime == _dt("2026-03-23T07:00:00Z")
        assert sessions[0].sleep_detail is not None
        assert sessions[0].sleep_detail.sleep_awake_minutes == 0
        assert sessions[1].start_datetime == _dt("2026-03-23T10:00:00Z")
        assert sessions[1].end_datetime == _dt("2026-03-23T10:40:00Z")

    def test_awake_only_upload_does_not_extend_the_stored_night(self, mocker: MockerFixture, db: Session) -> None:
        """Trailing awake stays pending instead of growing the stored night."""
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        user = UserFactory()

        handle_sleep_data(db, _sleep_request(*self.NIGHT), str(user.id))
        handle_sleep_data(
            db, _sleep_request(("M4", "awake", "2026-03-23T07:00:00Z", "2026-03-23T08:30:00Z")), str(user.id)
        )

        sessions = _sleep_sessions(db, user)
        assert len(sessions) == 1
        assert sessions[0].end_datetime == _dt("2026-03-23T07:00:00Z")
        assert sessions[0].sleep_detail is not None
        assert sessions[0].sleep_detail.sleep_awake_minutes == 0

        # The awake is still waiting for the upload that brings the rest of the night.
        assert load_sleep_states(str(user.id))

    def test_awake_only_session_is_dropped_once_the_writer_goes_quiet(self, mocker: MockerFixture, db: Session) -> None:
        """Awake that no upload continued leaves Redis and the active users instead of lingering."""
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        session_local = mocker.patch(
            "app.integrations.celery.tasks.finalize_stale_sleep_task.SessionLocal", autospec=True
        )
        session_local.return_value.__enter__.return_value = db
        user = UserFactory()

        handle_sleep_data(db, _sleep_request(*self.NIGHT), str(user.id))
        handle_sleep_data(
            db, _sleep_request(("M4", "awake", "2026-03-23T07:00:00Z", "2026-03-23T08:30:00Z")), str(user.id)
        )
        with time_machine.travel(datetime.now(timezone.utc) + timedelta(hours=3), tick=False):
            finalize_stale_sleeps()

        assert load_sleep_states(str(user.id)) == {}
        assert str(user.id) not in get_redis_client().smembers(active_users_key())
        assert len(_sleep_sessions(db, user)) == 1

    def test_merge_keeps_the_awake_the_stored_night_already_counted(self, mocker: MockerFixture, db: Session) -> None:
        """A split night keeps the awake a single upload would keep."""
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        user = UserFactory()
        oura = {"name": "Oura", "device_type": "ring", "device_model": "Oura4"}
        in_bed_then_awake = (
            ("M5", "in_bed", "2026-03-22T23:00:00Z", "2026-03-23T03:00:00Z"),
            ("M6", "awake", "2026-03-22T23:00:00Z", "2026-03-22T23:30:00Z"),
            ("M7", "light", "2026-03-22T23:30:00Z", "2026-03-23T03:00:00Z"),
        )
        rest_of_night = (("M8", "light", "2026-03-23T03:00:00Z", "2026-03-23T07:00:00Z"),)

        handle_sleep_data(db, _sleep_request(*in_bed_then_awake, source=oura), str(user.id))
        handle_sleep_data(db, _sleep_request(*rest_of_night, source=oura), str(user.id))

        sessions = _sleep_sessions(db, user)
        assert len(sessions) == 1
        assert sessions[0].start_datetime == _dt("2026-03-22T23:00:00Z")
        assert sessions[0].end_datetime == _dt("2026-03-23T07:00:00Z")
        assert sessions[0].sleep_detail is not None
        assert sessions[0].sleep_detail.sleep_awake_minutes == 30
        assert sessions[0].sleep_detail.sleep_total_duration_minutes == 450

    def test_bridge_preserves_generic_sleep_outside_detailed_stages(self, mocker: MockerFixture, db: Session) -> None:
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        user = UserFactory()
        for sample in (
            ("late", "rem", "2026-03-23T06:00:00Z", "2026-03-23T07:00:00Z"),
            ("early", "sleeping", "2026-03-23T01:00:00Z", "2026-03-23T03:00:00Z"),
            ("bridge", "deep", "2026-03-23T04:00:00Z", "2026-03-23T05:00:00Z"),
        ):
            handle_sleep_data(db, _sleep_request(sample), str(user.id))

        [night] = _sleep_sessions(db, user)
        assert night.sleep_detail is not None
        assert night.sleep_detail.sleep_total_duration_minutes == 240
        assert night.sleep_detail.sleep_deep_minutes == 60
        assert night.sleep_detail.sleep_rem_minutes == 60

    @pytest.mark.parametrize("full_replay", [False, True], ids=["gap-only", "full-replay"])
    def test_upload_bridging_two_stored_sessions_counts_each_stage_once(
        self, mocker: MockerFixture, db: Session, full_replay: bool
    ) -> None:
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        user = UserFactory()
        nap = ("nap", "light", "2026-03-22T18:00:00Z", "2026-03-22T19:00:00Z")
        early = ("early", "light", "2026-03-23T01:00:00Z", "2026-03-23T03:00:00Z")
        middle = ("middle", "deep", "2026-03-23T04:00:00Z", "2026-03-23T05:00:00Z")
        late = ("late", "rem", "2026-03-23T06:00:00Z", "2026-03-23T07:00:00Z")

        for sample in (nap, late, early):
            handle_sleep_data(db, _sleep_request(sample), str(user.id))
        assert len(_sleep_sessions(db, user)) == 3

        # A refreshed upload can give the same interval a different external ID.
        refreshed = ("refreshed", early[1], early[2], early[3])
        upload = _sleep_request(refreshed, middle, late) if full_replay else _sleep_request(middle)
        for _ in range(2):
            handle_sleep_data(db, upload, str(user.id))
            sessions = sorted(_sleep_sessions(db, user), key=lambda record: record.start_datetime)
            assert len(sessions) == 2
            assert sessions[0].start_datetime == _dt(nap[2])
            night = sessions[1]
            assert night.start_datetime == _dt(early[2])
            assert night.end_datetime == _dt(late[3])
            assert night.sleep_detail is not None
            assert night.sleep_detail.sleep_total_duration_minutes == 240

    def test_in_bed_before_sleep_does_not_bridge_an_earlier_session(self, mocker: MockerFixture, db: Session) -> None:
        """The lookup starts where the night's stages do, not where a wider in_bed does."""
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        user = UserFactory()

        handle_sleep_data(
            db, _sleep_request(("M9", "light", "2026-03-22T19:00:00Z", "2026-03-22T19:30:00Z")), str(user.id)
        )
        handle_sleep_data(
            db,
            _sleep_request(
                ("M10", "in_bed", "2026-03-22T21:00:00Z", "2026-03-23T07:00:00Z"),
                ("M11", "light", "2026-03-22T23:00:00Z", "2026-03-23T07:00:00Z"),
            ),
            str(user.id),
        )

        sessions = sorted(_sleep_sessions(db, user), key=lambda record: record.start_datetime)
        assert [(s.start_datetime, s.end_datetime) for s in sessions] == [
            (_dt("2026-03-22T19:00:00Z"), _dt("2026-03-22T19:30:00Z")),
            (_dt("2026-03-22T23:00:00Z"), _dt("2026-03-23T07:00:00Z")),
        ]

    def test_stored_stage_wins_a_tie_with_a_new_one(self, mocker: MockerFixture, db: Session) -> None:
        """A merge resolves stages starting at the same time in favour of the stored night."""
        mocker.patch("app.services.sdk.sleep_service.celery_app", autospec=True)
        user = UserFactory()

        handle_sleep_data(
            db,
            _sleep_request(
                ("M12", "light", "2026-03-22T23:00:00Z", "2026-03-23T03:00:00Z"),
                ("M13", "awake", "2026-03-23T03:00:00Z", "2026-03-23T03:30:00Z"),
            ),
            str(user.id),
        )
        handle_sleep_data(
            db, _sleep_request(("M14", "deep", "2026-03-23T03:00:00Z", "2026-03-23T05:00:00Z")), str(user.id)
        )

        sessions = _sleep_sessions(db, user)
        assert len(sessions) == 1
        assert sessions[0].sleep_detail is not None
        assert sessions[0].sleep_detail.sleep_awake_minutes == 30
        assert sessions[0].sleep_detail.sleep_deep_minutes == 90
