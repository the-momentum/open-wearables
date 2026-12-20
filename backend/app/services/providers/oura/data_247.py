"""Oura Ring 247 Data implementation for sleep, readiness, heart rate, activity, and SpO2."""

from collections.abc import Callable, Iterator
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import groupby
from typing import Any
from uuid import UUID, uuid4

from app.config import settings
from app.constants.series_types.oura.sleep_phase import SLEEP_PHASE_MAP
from app.constants.sleep import SleepStageType
from app.database import DbSession
from app.models import EventRecord
from app.repositories import EventRecordRepository, UserConnectionRepository
from app.repositories.data_point_series_repository import WriteCounts
from app.schemas.enums import EventCategory, HealthScoreCategory, ProviderName, SeriesType, daily_total_flag
from app.schemas.model_crud.activities import (
    CalendarPeriod,
    EventRecordCreate,
    EventRecordDetailCreate,
    HealthScoreCreate,
    ScoreComponent,
    SessionValue,
    SleepStage,
    TimeSeriesSampleCreate,
)
from app.schemas.providers.oura import (
    OuraDailyActivityJSON,
    OuraDailyReadinessJSON,
    OuraDailySleepJSON,
    OuraSleepJSON,
)
from app.schemas.providers.oura.imports import OuraIntervalData, OuraMetJSON, OuraPersonalInfoJSON
from app.services.event_record_service import event_record_service
from app.services.health_score_service import health_score_service
from app.services.providers.api_client import make_authenticated_request
from app.services.providers.oura.coverage import (
    ACTIVITY_SERIES,
    PERSONAL_INFO_SERIES,
    READINESS_SERIES,
    SLEEP_INTERVAL_SERIES,
    SLEEP_SCALAR_SERIES,
)
from app.services.providers.sync_247_result import Sync247Result, Sync247Run
from app.services.providers.templates.base_247_data import Base247DataTemplate
from app.services.providers.templates.base_oauth import BaseOAuthTemplate
from app.services.raw_payload_storage import store_raw_payload
from app.services.timeseries_service import timeseries_service
from app.utils.conversion import energy_difference, seconds_to_minutes
from app.utils.dates import offset_of, offset_to_iso, parse_iso_datetime, to_rfc3339
from app.utils.structured_logging import LogContext, get_logger

logger = get_logger(__name__)

_HEART_RATE_CHUNK_DAYS = 30


class Oura247Data(Base247DataTemplate):
    """Oura implementation for 247 data (sleep, readiness, activity, HR, SpO2)."""

    def __init__(
        self,
        provider_name: str,
        api_base_url: str,
        oauth: BaseOAuthTemplate,
    ):
        super().__init__(provider_name, api_base_url, oauth)
        self.event_record_repo = EventRecordRepository(EventRecord)
        self.connection_repo = UserConnectionRepository()

    def _make_api_request(
        self,
        db: DbSession,
        user_id: UUID,
        endpoint: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Make authenticated request to Oura API."""
        return make_authenticated_request(
            db=db,
            user_id=user_id,
            connection_repo=self.connection_repo,
            oauth=self.oauth,
            api_base_url=self.api_base_url,
            provider_name=self.provider_name,
            endpoint=endpoint,
            method="GET",
            params=params,
            headers=headers,
        )

    def _paginate(
        self,
        db: DbSession,
        user_id: UUID,
        endpoint: str,
        params: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Generic paginator for Oura API endpoints that return {data: [...], next_token: ...}."""
        all_data: list[dict[str, Any]] = []
        next_token: str | None = None

        while True:
            request_params = {**params}
            if next_token:
                request_params["next_token"] = next_token

            try:
                response = self._make_api_request(db, user_id, endpoint, params=request_params)
                store_raw_payload(
                    source="api_response",
                    provider="oura",
                    payload=response,
                    user_id=str(user_id),
                    trace_id=endpoint,
                )

                data = response.get("data", []) if isinstance(response, dict) else []
                all_data.extend(data)

                next_token = response.get("next_token") if isinstance(response, dict) else None
                if not data or not next_token:
                    break

            except Exception as e:
                logger.error(
                    "Error fetching endpoint",
                    action="oura_api_fetch_error",
                    endpoint=endpoint,
                    error=str(e),
                    user_id=str(user_id),
                )
                if all_data:
                    logger.warning(
                        "Returning partial data due to error",
                        action="oura_api_partial_data",
                        endpoint=endpoint,
                        error=str(e),
                        user_id=str(user_id),
                    )
                    break
                raise

        return all_data

    # -------------------------------------------------------------------------
    # Daily Activity Data - /v2/usercollection/daily_activity
    # -------------------------------------------------------------------------

    def get_activity_samples(
        self,
        db: DbSession,
        user_id: UUID,
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]:
        """Fetch daily activity data from Oura API."""
        params = {
            "start_date": start_time.strftime("%Y-%m-%d"),
            "end_date": end_time.strftime("%Y-%m-%dT23:59:59"),
        }
        return self._paginate(db, user_id, "/v2/usercollection/daily_activity", params)

    def _normalize_activity_scores(
        self,
        activity_items: list[OuraDailyActivityJSON],
        user_id: UUID,
    ) -> list[HealthScoreCreate]:
        """Normalize Oura daily activity scores to HealthScoreCreate."""
        result = []
        for activity in activity_items:
            if activity.score is None:
                continue

            timestamp_str = activity.timestamp or (f"{activity.day}T00:00:00+00:00" if activity.day else None)
            if not timestamp_str:
                continue

            try:
                recorded_at = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                continue

            components = None
            if activity.contributors and isinstance(activity.contributors, dict):
                components = {
                    k: ScoreComponent(value=int(v)) for k, v in activity.contributors.items() if v is not None
                }

            result.append(
                HealthScoreCreate(
                    id=uuid4(),
                    user_id=user_id,
                    category=HealthScoreCategory.ACTIVITY,
                    value=activity.score,
                    provider=ProviderName.OURA,
                    recorded_at=recorded_at,
                    components=components or None,
                )
            )
        return result

    @staticmethod
    def _expand_met_series(met: OuraMetJSON | None, class_5_min: str | None) -> list[dict[str, Any]]:
        """Expand an Oura intraday MET series into individual timestamped samples."""
        if met is None or not met.items or not met.interval or met.interval < 0 or class_5_min is None:
            return []

        start = parse_iso_datetime(met.timestamp)
        if start is None or start.tzinfo is None:
            return []

        zone_offset = None
        if (utcoff := start.utcoffset()) is not None:
            zone_offset = offset_to_iso(int(utcoff.total_seconds()))

        measured_seconds = len(class_5_min) * 300
        measured_items = len(met.items) if measured_seconds == 86_400 else measured_seconds // int(met.interval)
        non_wear_value = 0.1

        samples = []
        for i, value in enumerate(met.items[:measured_items]):
            if value is None or value == non_wear_value:
                continue

            elapsed_seconds = met.interval * i
            try:
                recorded_at = start + timedelta(seconds=elapsed_seconds)
            except OverflowError:
                return []

            samples.append(
                {
                    "recorded_at": recorded_at,
                    "value": value,
                    "zone_offset": zone_offset,
                    "window_seconds": int(met.interval),
                }
            )

        return samples

    def normalize_activity_samples(
        self,
        raw_samples: list[dict[str, Any]],
        user_id: UUID,
    ) -> tuple[dict[str, list[dict[str, Any]]], list[HealthScoreCreate]]:  # ty:ignore[incompatible-method-override]
        """Normalize daily activity data into categorized samples and health scores."""
        activity_items = [OuraDailyActivityJSON(**item) for item in raw_samples]
        activity_scores = self._normalize_activity_scores(activity_items, user_id)

        result: dict[str, list[dict[str, Any]]] = {
            "steps": [],
            "energy": [],
            "basal_energy": [],
            "distance": [],
            "active_time": [],
            "exercise_time": [],
            "met": [],
        }

        for activity in activity_items:
            timestamp_str = activity.timestamp or (f"{activity.day}T00:00:00+00:00" if activity.day else None)
            if not timestamp_str:
                continue

            try:
                recorded_at = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                continue

            activity_zone_offset = None
            utcoff = recorded_at.utcoffset()
            if utcoff is not None:
                activity_zone_offset = offset_to_iso(int(utcoff.total_seconds()))

            if activity.steps is not None:
                result["steps"].append(
                    {
                        "recorded_at": recorded_at,
                        "value": activity.steps,
                        "zone_offset": activity_zone_offset,
                        "day": activity.day,
                    }
                )
            if activity.active_calories is not None:
                result["energy"].append(
                    {
                        "recorded_at": recorded_at,
                        "value": activity.active_calories,
                        "zone_offset": activity_zone_offset,
                        "day": activity.day,
                    }
                )
            # total_calories includes BMR; active_calories doesn't
            basal = energy_difference(activity.total_calories, activity.active_calories)
            if basal is not None:
                result["basal_energy"].append(
                    {
                        "recorded_at": recorded_at,
                        "value": basal,
                        "zone_offset": activity_zone_offset,
                        "day": activity.day,
                    }
                )
            if activity.equivalent_walking_distance is not None:
                result["distance"].append(
                    {
                        "recorded_at": recorded_at,
                        "value": activity.equivalent_walking_distance,
                        "zone_offset": activity_zone_offset,
                        "day": activity.day,
                    }
                )
            minutes_by_series = {
                "active_time": seconds_to_minutes(
                    activity.high_activity_time, activity.medium_activity_time, activity.low_activity_time
                ),
                "exercise_time": seconds_to_minutes(activity.high_activity_time, activity.medium_activity_time),
            }
            for key, minutes in minutes_by_series.items():
                if minutes is not None:
                    result[key].append(
                        {
                            "recorded_at": recorded_at,
                            "value": minutes,
                            "zone_offset": activity_zone_offset,
                            "day": activity.day,
                        }
                    )
            result["met"].extend(self._expand_met_series(activity.met, activity.class_5_min))

        return result, activity_scores

    def save_activity_data(
        self,
        db: DbSession,
        user_id: UUID,
        normalized: tuple[dict[str, list[dict[str, Any]]], list[HealthScoreCreate]],
        log_ctx: LogContext | None = None,
    ) -> WriteCounts:
        """Save daily activity data as SeriesSample and health scores."""
        provider_user_id, trace_id = log_ctx or LogContext()
        activity_samples, health_scores = normalized
        samples: list[TimeSeriesSampleCreate] = []
        for key, series_type in ACTIVITY_SERIES.items():
            for item in activity_samples.get(key, []):
                try:
                    samples.append(
                        TimeSeriesSampleCreate(
                            user_id=user_id,
                            source=self.provider_name,
                            recorded_at=item["recorded_at"],
                            zone_offset=item.get("zone_offset"),
                            window_seconds=item.get("window_seconds"),
                            value=Decimal(str(item["value"])),
                            series_type=series_type,
                            is_daily_total=daily_total_flag(series_type, is_daily=True),
                            period=CalendarPeriod.of_date(item["day"], item.get("zone_offset"))
                            if item.get("day")
                            else None,
                        )
                    )
                except Exception as e:
                    logger.warning(
                        "Failed to save activity metric",
                        action="oura_activity_save_error",
                        metric=key,
                        error=str(e),
                        user_id=str(user_id),
                        provider_user_id=provider_user_id,
                        trace_id=trace_id,
                    )

        counts = WriteCounts(0, 0)
        if samples:
            counts = timeseries_service.bulk_create_samples(db, samples)
        if health_scores:
            counts += health_score_service.bulk_create(db, health_scores)
        if samples or health_scores:
            db.commit()
        return counts

    # -------------------------------------------------------------------------
    # Cardiovascular age - /v2/usercollection/daily_cardiovascular_age
    # -------------------------------------------------------------------------

    def get_cardiovascular_age_samples(
        self,
        db: DbSession,
        user_id: UUID,
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]:
        """Fetch daily cardiovascular age data from Oura API."""
        params = {
            "start_date": start_time.strftime("%Y-%m-%d"),
            "end_date": end_time.strftime("%Y-%m-%dT23:59:59"),
        }
        return self._paginate(db, user_id, "/v2/usercollection/daily_cardiovascular_age", params)

    def normalize_cardiovascular_age_samples(
        self,
        raw_samples: list[dict[str, Any]],
        user_id: UUID,
    ) -> list[tuple[datetime, float]]:
        """Normalize daily cardiovascular age data into (recorded_at, value) pairs."""
        result: list[tuple[datetime, float]] = []

        for item in raw_samples:
            day = item.get("day")
            cardiovascular_age = item.get("vascular_age")

            if cardiovascular_age is None or not day:
                continue

            try:
                recorded_at = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                result.append((recorded_at, cardiovascular_age))
            except (ValueError, AttributeError):
                continue

        return result

    def save_cardiovascular_age_data(
        self,
        db: DbSession,
        user_id: UUID,
        normalized: list[tuple[datetime, float]],
        log_ctx: LogContext | None = None,
    ) -> WriteCounts:
        """Save daily cardiovascular age data as SeriesSample."""
        provider_user_id, trace_id = log_ctx or LogContext()
        samples: list[TimeSeriesSampleCreate] = []

        for recorded_at, value in normalized:
            try:
                samples.append(
                    TimeSeriesSampleCreate(
                        user_id=user_id,
                        source=self.provider_name,
                        recorded_at=recorded_at,
                        value=Decimal(str(value)),
                        series_type=SeriesType.cardiovascular_age,
                        period=CalendarPeriod.of_date(recorded_at.date()),
                    )
                )
            except Exception as e:
                logger.warning(
                    "Failed to save cardiovascular age data",
                    action="oura_cardiovascular_age_save_error",
                    error=str(e),
                    user_id=str(user_id),
                    provider_user_id=provider_user_id,
                    trace_id=trace_id,
                )

        counts = WriteCounts(0, 0)
        if samples:
            counts = timeseries_service.bulk_create_samples(db, samples)
            db.commit()
        return counts

    # -------------------------------------------------------------------------
    # Readiness Data
    # -------------------------------------------------------------------------

    def get_readiness_data(
        self,
        db: DbSession,
        user_id: UUID,
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]:
        """Fetch daily readiness (recovery) data from Oura API."""
        params = {
            "start_date": start_time.strftime("%Y-%m-%d"),
            "end_date": end_time.strftime("%Y-%m-%dT23:59:59"),
        }
        return self._paginate(db, user_id, "/v2/usercollection/daily_readiness", params)

    def _normalize_readiness_scores(
        self,
        readiness: list[OuraDailyReadinessJSON],
        user_id: UUID,
    ) -> list[HealthScoreCreate]:
        """Normalize Oura readiness data to HealthScoreCreate."""
        scores = []
        for item in readiness:
            if item.score is None:
                continue

            recorded_at = None
            if item.timestamp:
                with suppress(ValueError, AttributeError):
                    recorded_at = datetime.fromisoformat(item.timestamp.replace("Z", "+00:00"))
            if recorded_at is None and item.day:
                with suppress(ValueError, AttributeError):
                    recorded_at = datetime.strptime(item.day, "%Y-%m-%d").replace(tzinfo=timezone.utc)

            if recorded_at is None:
                continue

            components = None
            if item.contributors and isinstance(item.contributors, dict):
                components = {k: ScoreComponent(value=int(v)) for k, v in item.contributors.items() if v is not None}

            scores.append(
                HealthScoreCreate(
                    id=uuid4(),
                    user_id=user_id,
                    category=HealthScoreCategory.READINESS,
                    value=item.score,
                    provider=ProviderName.OURA,
                    recorded_at=recorded_at,
                    components=components or None,
                )
            )
        return scores

    def normalize_readiness(
        self,
        raw_items: list[dict[str, Any]],
        user_id: UUID,
    ) -> tuple[list[dict[str, Any]], list[HealthScoreCreate]]:
        """Normalize Oura readiness data to internal schema."""
        readiness_items = [OuraDailyReadinessJSON(**item) for item in raw_items]
        recovery_metrics: list[dict[str, Any]] = []

        readiness_scores = self._normalize_readiness_scores(readiness_items, user_id)

        for readiness in readiness_items:
            timestamp = None
            if readiness.timestamp:
                try:
                    timestamp = datetime.fromisoformat(readiness.timestamp.replace("Z", "+00:00"))
                except (ValueError, AttributeError):
                    continue
            elif readiness.day:
                try:
                    timestamp = datetime.strptime(readiness.day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                except (ValueError, AttributeError):
                    continue

            if timestamp is None:
                continue

            recovery_metrics.append(
                {
                    "user_id": user_id,
                    "provider": self.provider_name,
                    "timestamp": timestamp,
                    "day": readiness.day,
                    "zone_offset": offset_of(timestamp),
                    "recovery_score": readiness.score,
                    "temperature_deviation": readiness.temperature_deviation,
                    "temperature_trend_deviation": readiness.temperature_trend_deviation,
                }
            )

        return recovery_metrics, readiness_scores

    def save_readiness_data(
        self,
        db: DbSession,
        user_id: UUID,
        normalized: tuple[list[dict[str, Any]], list[HealthScoreCreate]],
        log_ctx: LogContext | None = None,
    ) -> WriteCounts:
        """Save normalized readiness data as SeriesSample and health scores."""
        provider_user_id, trace_id = log_ctx or LogContext()
        recovery_metrics, health_scores = normalized

        metrics = list(READINESS_SERIES.items())

        samples: list[TimeSeriesSampleCreate] = []
        for normalized_readiness in recovery_metrics:
            timestamp = normalized_readiness.get("timestamp")
            if not timestamp:
                continue
            for field_name, series_type in metrics:
                value = normalized_readiness.get(field_name)
                if value is not None:
                    try:
                        samples.append(
                            TimeSeriesSampleCreate(
                                user_id=user_id,
                                source=self.provider_name,
                                recorded_at=timestamp,
                                value=Decimal(str(value)),
                                series_type=series_type,
                                period=CalendarPeriod.of_date(day, normalized_readiness.get("zone_offset"))
                                if (day := normalized_readiness.get("day"))
                                else None,
                            )
                        )
                    except Exception as e:
                        logger.warning(
                            "Failed to save readiness metric",
                            action="oura_readiness_save_error",
                            field=field_name,
                            error=str(e),
                            user_id=str(user_id),
                            provider_user_id=provider_user_id,
                            trace_id=trace_id,
                        )

        counts = WriteCounts(0, 0)
        if samples:
            counts = timeseries_service.bulk_create_samples(db, samples)
        if health_scores:
            counts += health_score_service.bulk_create(db, health_scores)
        if samples or health_scores:
            db.commit()
        return counts

    # -------------------------------------------------------------------------
    # Sleep Data
    # -------------------------------------------------------------------------

    def get_sleep_data(
        self,
        db: DbSession,
        user_id: UUID,
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]:
        """Fetch sleep data from Oura API."""
        params = {
            "start_date": start_time.strftime("%Y-%m-%d"),
            "end_date": end_time.strftime("%Y-%m-%dT23:59:59"),
        }
        return self._paginate(db, user_id, "/v2/usercollection/sleep", params)

    def _extract_sleep_stages(
        self, hypnogram: str | None, epoch_seconds: int, sleep_start: str | None
    ) -> list[SleepStage]:
        """Convert an Oura hypnogram string (one digit per epoch) into a list of SleepStage."""
        parsed_start = parse_iso_datetime(sleep_start)
        if not hypnogram or parsed_start is None:
            return []

        phase_start = parsed_start.astimezone(timezone.utc)
        stages: list[SleepStage] = []

        for stage, group in groupby(hypnogram, lambda x: SLEEP_PHASE_MAP.get(x, SleepStageType.UNKNOWN)):
            occurrences = len(list(group))
            phase_end = phase_start + timedelta(seconds=epoch_seconds * occurrences)
            stages.append(SleepStage(stage=stage, start_time=phase_start, end_time=phase_end))
            phase_start = phase_end

        return stages

    def normalize_sleeps(
        self,
        raw_sleep: list[dict[str, Any]],
        user_id: UUID,
    ) -> list[dict[str, Any]]:
        """Normalize Oura sleep data to internal schema."""
        result = []
        for item in raw_sleep:
            sleep = OuraSleepJSON(**item)

            # Skip false detections and user-deleted records — not genuine sleep events
            if sleep.type in {"rest", "deleted"}:
                continue

            start_time = sleep.bedtime_start
            end_time = sleep.bedtime_end

            # Oura provides durations in seconds
            duration_seconds = sleep.time_in_bed or 0
            deep_seconds = sleep.deep_sleep_duration
            light_seconds = sleep.light_sleep_duration
            rem_seconds = sleep.rem_sleep_duration
            awake_seconds = sleep.awake_time

            # If duration is 0 but we have start/end, calculate
            if duration_seconds == 0 and start_time and end_time:
                try:
                    start_dt = datetime.fromisoformat(start_time.replace("Z", "+00:00"))
                    end_dt = datetime.fromisoformat(end_time.replace("Z", "+00:00"))
                    duration_seconds = int((end_dt - start_dt).total_seconds())
                except (ValueError, AttributeError):
                    pass

            # Prefer the 30-second hypnogram; fall back to the coarser 5-minute one.
            if sleep.sleep_phase_30_sec:
                sleep_stages = self._extract_sleep_stages(sleep.sleep_phase_30_sec, 30, start_time)
            else:
                sleep_stages = self._extract_sleep_stages(sleep.sleep_phase_5_min, 300, start_time)

            internal_id = uuid4()

            result.append(
                {
                    "id": internal_id,
                    "user_id": user_id,
                    "provider": self.provider_name,
                    "timestamp": start_time or end_time,
                    "start_time": start_time,
                    "end_time": end_time,
                    "duration_seconds": duration_seconds,
                    "efficiency_percent": float(sleep.efficiency) if sleep.efficiency is not None else None,
                    "is_nap": sleep.type in {"sleep", "late_nap"},
                    "stages": {
                        "deep_seconds": deep_seconds,
                        "light_seconds": light_seconds,
                        "rem_seconds": rem_seconds,
                        "awake_seconds": awake_seconds,
                    },
                    "stage_timestamps": sleep_stages,
                    "average_breath": sleep.average_breath,
                    "average_heart_rate": sleep.average_heart_rate,
                    "average_hrv": sleep.average_hrv,
                    "lowest_heart_rate": sleep.lowest_heart_rate,
                    "heart_rate": sleep.heart_rate,
                    "hrv": sleep.hrv,
                    "oura_sleep_id": sleep.id,
                    "raw": raw_sleep,
                }
            )
        return result

    def save_sleep_data(
        self,
        db: DbSession,
        user_id: UUID,
        normalized_items: list[dict[str, Any]],
        log_ctx: LogContext | None = None,
    ) -> int:
        """Save normalized sleep data to database as EventRecord with SleepDetails."""
        provider_user_id, trace_id = log_ctx or LogContext()
        count = 0
        for normalized_sleep in normalized_items:
            sleep_id = normalized_sleep["id"]

            start_dt = None
            end_dt = None
            zone_offset = None
            if normalized_sleep.get("start_time"):
                start_time = normalized_sleep["start_time"]
                if isinstance(start_time, str):
                    start_dt = datetime.fromisoformat(start_time.replace("Z", "+00:00"))
                elif isinstance(start_time, datetime):
                    start_dt = start_time

            if normalized_sleep.get("end_time"):
                end_time = normalized_sleep["end_time"]
                if isinstance(end_time, str):
                    end_dt = datetime.fromisoformat(end_time.replace("Z", "+00:00"))
                elif isinstance(end_time, datetime):
                    end_dt = end_time

            if not start_dt or not end_dt:
                logger.warning(
                    "Skipping sleep record: missing start/end time",
                    action="oura_sleep_skip",
                    sleep_id=str(sleep_id),
                    user_id=str(user_id),
                    provider_user_id=provider_user_id,
                    trace_id=trace_id,
                )
                continue

            utcoff = start_dt.utcoffset()
            if utcoff is not None:
                zone_offset = offset_to_iso(int(utcoff.total_seconds()))

            record = EventRecordCreate(
                id=sleep_id,
                category=EventCategory.SLEEP,
                type="sleep_session",
                source_name="Oura",
                device_model=None,
                duration_seconds=normalized_sleep.get("duration_seconds"),
                start_datetime=start_dt,
                end_datetime=end_dt,
                zone_offset=zone_offset,
                external_id=str(normalized_sleep.get("oura_sleep_id"))
                if normalized_sleep.get("oura_sleep_id")
                else None,
                source=self.provider_name,
                user_id=user_id,
            )

            stages = normalized_sleep.get("stages", {})
            deep_seconds = stages.get("deep_seconds")
            light_seconds = stages.get("light_seconds")
            rem_seconds = stages.get("rem_seconds")
            time_in_bed_minutes = normalized_sleep.get("duration_seconds", 0) // 60

            detail = EventRecordDetailCreate(
                record_id=sleep_id,
                sleep_total_duration_minutes=seconds_to_minutes(deep_seconds, light_seconds, rem_seconds),
                sleep_time_in_bed_minutes=time_in_bed_minutes,
                sleep_efficiency_score=Decimal(str(normalized_sleep.get("efficiency_percent", 0)))
                if normalized_sleep.get("efficiency_percent") is not None
                else None,
                sleep_deep_minutes=seconds_to_minutes(deep_seconds),
                sleep_light_minutes=seconds_to_minutes(light_seconds),
                sleep_rem_minutes=seconds_to_minutes(rem_seconds),
                sleep_awake_minutes=seconds_to_minutes(stages.get("awake_seconds")),
                is_nap=normalized_sleep.get("is_nap", False),
                sleep_stages=normalized_sleep.get("stage_timestamps", []),
            )

            sleep_record_id = None
            try:
                stored = event_record_service.create_or_merge_sleep(
                    db, user_id, record, detail, settings.sleep_end_gap_minutes
                )
                sleep_record_id = stored.id
                count += 1
            except Exception as e:
                db.rollback()
                logger.error(
                    "Error saving sleep record",
                    action="oura_sleep_save_error",
                    sleep_id=str(sleep_id),
                    error=str(e),
                    user_id=str(user_id),
                    provider_user_id=provider_user_id,
                    trace_id=trace_id,
                )

            hr: OuraIntervalData | None = normalized_sleep.get("heart_rate")
            hrv: OuraIntervalData | None = normalized_sleep.get("hrv")

            for interval_data, series_type, action in (
                (hr, SLEEP_INTERVAL_SERIES["heart_rate"], "oura_sleep_hr_save_error"),
                (hrv, SLEEP_INTERVAL_SERIES["hrv"], "oura_hrv_save_error"),
            ):
                if not (interval_data and interval_data.timestamp and interval_data.interval and interval_data.items):
                    continue
                try:
                    start = datetime.fromisoformat(interval_data.timestamp.replace("Z", "+00:00"))
                    interval_utcoff = start.utcoffset()
                    interval_zone_offset = (
                        offset_to_iso(int(interval_utcoff.total_seconds())) if interval_utcoff is not None else None
                    )
                    samples = [
                        TimeSeriesSampleCreate(
                            user_id=user_id,
                            source=self.provider_name,
                            recorded_at=start + timedelta(seconds=interval_data.interval * i),
                            zone_offset=interval_zone_offset,
                            value=Decimal(str(value)),
                            series_type=series_type,
                        )
                        for i, value in enumerate(interval_data.items)
                        if value is not None
                    ]
                    if samples:
                        timeseries_service.bulk_create_samples(db, samples)
                        db.commit()
                except Exception as e:
                    logger.warning(
                        "Failed to save interval timeseries",
                        action=action,
                        sleep_id=str(sleep_id),
                        error=str(e),
                        user_id=str(user_id),
                        provider_user_id=provider_user_id,
                        trace_id=trace_id,
                    )

            if start_dt is not None:
                for raw_key, series_type in SLEEP_SCALAR_SERIES.items():
                    scalar_value = normalized_sleep.get(raw_key)
                    if scalar_value is None:
                        continue
                    try:
                        timeseries_service.bulk_create_samples(
                            db,
                            [
                                TimeSeriesSampleCreate(
                                    user_id=user_id,
                                    source=self.provider_name,
                                    recorded_at=start_dt,
                                    zone_offset=zone_offset,
                                    value=Decimal(str(scalar_value)),
                                    series_type=series_type,
                                    session=SessionValue(record_id=sleep_record_id) if sleep_record_id else None,
                                )
                            ],
                        )
                        db.commit()
                    except Exception as e:
                        logger.warning(
                            "Failed to save sleep scalar series",
                            action=f"oura_{series_type.value}_save_error",
                            series_type=series_type.value,
                            sleep_id=str(sleep_id),
                            error=str(e),
                            user_id=str(user_id),
                            provider_user_id=provider_user_id,
                            trace_id=trace_id,
                        )

        return count

    # -------------------------------------------------------------------------
    # Daily Sleep Score - /v2/usercollection/daily_sleep
    # -------------------------------------------------------------------------

    def get_daily_sleep_score_data(
        self,
        db: DbSession,
        user_id: UUID,
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]:
        """Fetch daily sleep scores from Oura API."""
        params = {
            "start_date": start_time.strftime("%Y-%m-%d"),
            "end_date": end_time.strftime("%Y-%m-%dT23:59:59"),
        }
        return self._paginate(db, user_id, "/v2/usercollection/daily_sleep", params)

    def normalize_daily_sleep_scores(
        self,
        raw_items: list[dict[str, Any]],
        user_id: UUID,
    ) -> list[HealthScoreCreate]:
        """Normalize Oura daily sleep scores to HealthScoreCreate."""
        result = []
        for item in raw_items:
            sleep = OuraDailySleepJSON(**item)

            if sleep.score is None:
                continue

            recorded_at = None
            if sleep.timestamp:
                with suppress(ValueError, AttributeError):
                    recorded_at = datetime.fromisoformat(sleep.timestamp.replace("Z", "+00:00"))
            if recorded_at is None and sleep.day:
                with suppress(ValueError, AttributeError):
                    recorded_at = datetime.strptime(sleep.day, "%Y-%m-%d").replace(tzinfo=timezone.utc)

            if recorded_at is None:
                continue

            components = None
            if sleep.contributors and isinstance(sleep.contributors, dict):
                components = {k: ScoreComponent(value=int(v)) for k, v in sleep.contributors.items() if v is not None}

            result.append(
                HealthScoreCreate(
                    id=uuid4(),
                    user_id=user_id,
                    category=HealthScoreCategory.SLEEP,
                    value=sleep.score,
                    provider=ProviderName.OURA,
                    recorded_at=recorded_at,
                    components=components or None,
                )
            )
        return result

    def save_daily_sleep_scores(
        self,
        db: DbSession,
        user_id: UUID,
        normalized: list[HealthScoreCreate],
    ) -> WriteCounts:
        """Save daily sleep scores via health_score_service."""
        counts = WriteCounts(0, 0)
        if normalized:
            counts = health_score_service.bulk_create(db, normalized)
            db.commit()
        return counts

    # -------------------------------------------------------------------------
    # Daily SpO2 Data
    # -------------------------------------------------------------------------

    def get_spo2_data(
        self,
        db: DbSession,
        user_id: UUID,
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]:
        """Fetch daily SpO2 data from Oura API."""
        params = {
            "start_date": start_time.strftime("%Y-%m-%d"),
            "end_date": end_time.strftime("%Y-%m-%dT23:59:59"),
        }
        return self._paginate(db, user_id, "/v2/usercollection/daily_spo2", params)

    def save_spo2_data(
        self,
        db: DbSession,
        user_id: UUID,
        raw_data: list[dict[str, Any]],
        log_ctx: LogContext | None = None,
    ) -> WriteCounts:
        """Save SpO2 data as SeriesSample."""
        provider_user_id, trace_id = log_ctx or LogContext()
        samples: list[TimeSeriesSampleCreate] = []
        for item in raw_data:
            day = item.get("day")
            if not day:
                continue

            try:
                recorded_at = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except (ValueError, AttributeError):
                continue

            spo2_pct = item.get("spo2_percentage")
            avg_spo2 = spo2_pct.get("average") if isinstance(spo2_pct, dict) else None
            if avg_spo2 is not None:
                try:
                    samples.append(
                        TimeSeriesSampleCreate(
                            user_id=user_id,
                            source=self.provider_name,
                            recorded_at=recorded_at,
                            value=Decimal(str(avg_spo2)),
                            series_type=SeriesType.oxygen_saturation,
                            period=CalendarPeriod.of_date(day),
                        )
                    )
                except Exception as e:
                    logger.warning(
                        "Failed to save SpO2 data",
                        action="oura_spo2_save_error",
                        error=str(e),
                        user_id=str(user_id),
                        provider_user_id=provider_user_id,
                        trace_id=trace_id,
                    )

            bdi = item.get("breathing_disturbance_index")
            if bdi is not None:
                try:
                    samples.append(
                        TimeSeriesSampleCreate(
                            user_id=user_id,
                            source=self.provider_name,
                            recorded_at=recorded_at,
                            value=Decimal(str(bdi)),
                            series_type=SeriesType.breathing_disturbance_index,
                            period=CalendarPeriod.of_date(day),
                        )
                    )
                except Exception as e:
                    logger.warning(
                        "Failed to save breathing disturbance index",
                        action="oura_bdi_save_error",
                        error=str(e),
                        user_id=str(user_id),
                        provider_user_id=provider_user_id,
                        trace_id=trace_id,
                    )

        counts = WriteCounts(0, 0)
        if samples:
            counts = timeseries_service.bulk_create_samples(db, samples)
            db.commit()
        return counts

    # -------------------------------------------------------------------------
    # Heart Rate Data
    # -------------------------------------------------------------------------

    def get_heart_rate_data(
        self,
        db: DbSession,
        user_id: UUID,
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]:
        """Fetch heart rate data from Oura API. Uses start_datetime/end_datetime (ISO 8601).

        Oura limits the timerange to 30 days per request; chunk accordingly.
        """
        results: list[dict[str, Any]] = []
        for chunk in self.iter_heart_rate_chunks(db, user_id, start_time, end_time):
            results.extend(chunk)
        return results

    def iter_heart_rate_chunks(
        self,
        db: DbSession,
        user_id: UUID,
        start_time: datetime,
        end_time: datetime,
    ) -> Iterator[list[dict[str, Any]]]:
        """Yield the window one 30-day request at a time, so the caller saves each chunk before the next."""
        chunk_start = start_time.astimezone(timezone.utc)
        end_utc = end_time.astimezone(timezone.utc)
        while chunk_start < end_utc:
            chunk_end = min(chunk_start + timedelta(days=_HEART_RATE_CHUNK_DAYS), end_utc)
            params = {
                "start_datetime": to_rfc3339(chunk_start),
                "end_datetime": to_rfc3339(chunk_end),
            }
            yield self._paginate(db, user_id, "/v2/usercollection/heartrate", params)
            chunk_start = chunk_end

    def save_heart_rate_window(
        self,
        run: Sync247Run,
        db: DbSession,
        user_id: UUID,
        start_time: datetime,
        end_time: datetime,
    ) -> None:
        """Save the heart rate window one 30-day request at a time, each chunk on its own step.

        Every chunk commits before the next request and adds to the same ``heart_rate`` outcome, so a
        request that fails later keeps the counts of the chunks already saved instead of zeroing them.

        The outcome is declared up front so a window that yields no chunk still reports as skipped
        instead of dropping the data type from the summary.
        """
        run.expect("heart_rate")
        try:
            for chunk in self.iter_heart_rate_chunks(db, user_id, start_time, end_time):
                with run.step("heart_rate", accumulate=True) as step:
                    step.record(self.save_heart_rate_data(db, user_id, chunk))
        except Exception as error:
            # The request for a later chunk failed: record it on the same data type, where the earlier counts stay.
            # A failed flush or commit leaves the session unusable, and the caller commits once more after this run,
            # so reset it here or that commit fails on the transaction the session no longer holds.
            if not db.is_active:
                db.rollback()
            run.fail("heart_rate", error)

    def save_heart_rate_data(
        self,
        db: DbSession,
        user_id: UUID,
        raw_data: list[dict[str, Any]],
    ) -> WriteCounts:
        """Save heart rate samples as SeriesSample."""
        samples: list[TimeSeriesSampleCreate] = []
        for item in raw_data:
            bpm = item.get("bpm")
            timestamp_str = item.get("timestamp")
            if bpm is None or not timestamp_str:
                continue

            try:
                recorded_at = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
                samples.append(
                    TimeSeriesSampleCreate(
                        user_id=user_id,
                        source=self.provider_name,
                        recorded_at=recorded_at,
                        value=Decimal(str(bpm)),
                        series_type=SeriesType.heart_rate,
                    )
                )
            except Exception as e:
                logger.warning(
                    "Failed to save HR sample",
                    action="oura_hr_save_error",
                    error=str(e),
                    user_id=str(user_id),
                )

        counts = WriteCounts(0, 0)
        if samples:
            counts = timeseries_service.bulk_create_samples(db, samples)
            db.commit()
        return counts

    # -------------------------------------------------------------------------
    # Personal Info Data (age, height, weight, etc.) - /v2/usercollection/personal_info
    # -------------------------------------------------------------------------

    def get_personal_info(
        self,
        db: DbSession,
        user_id: UUID,
    ) -> dict[str, Any]:
        """Fetch personal info data from Oura API."""
        return self._make_api_request(db, user_id, "/v2/usercollection/personal_info") or {}

    def normalize_personal_info(
        self,
        raw_info: dict[str, Any],
        user_id: UUID,
    ) -> dict[str, Any]:
        """Normalize personal info data."""
        try:
            personal_info = OuraPersonalInfoJSON(**raw_info)
            return {
                "weight": personal_info.weight,
                "height": personal_info.height,
            }
        except Exception as e:
            logger.warning(
                "Failed to normalize personal info",
                action="oura_personal_info_normalization_error",
                error=str(e),
                user_id=str(user_id),
            )
            return {}

    def save_personal_info(
        self,
        db: DbSession,
        user_id: UUID,
        raw_data: dict[str, Any],
    ) -> WriteCounts:
        """Save personal info (weight, height) as SeriesSample.

        Only saves when the value has changed from the most recent stored entry.
        """
        normalized = self.normalize_personal_info(raw_data, user_id)
        if not normalized:
            return WriteCounts(0, 0)

        now = datetime.now(timezone.utc)
        latest = timeseries_service.crud.get_latest_values_for_types(
            db, user_id, before_date=now, series_types=list(PERSONAL_INFO_SERIES.values())
        )

        samples: list[TimeSeriesSampleCreate] = []

        if (weight := normalized.get("weight")) is not None:
            new_weight = Decimal(str(weight))
            latest_weight = latest.get(PERSONAL_INFO_SERIES["weight"])
            if latest_weight is None or abs(Decimal(str(latest_weight[0])) - new_weight) > Decimal("0.01"):
                samples.append(
                    TimeSeriesSampleCreate(
                        user_id=user_id,
                        source=self.provider_name,
                        recorded_at=now,
                        value=new_weight,
                        series_type=PERSONAL_INFO_SERIES["weight"],
                    )
                )

        if (height := normalized.get("height")) is not None:
            new_height = Decimal(str(round(height * 100, 2)))  # meters → cm
            latest_height = latest.get(PERSONAL_INFO_SERIES["height"])
            if latest_height is None or abs(Decimal(str(latest_height[0])) - new_height) > Decimal("0.01"):
                samples.append(
                    TimeSeriesSampleCreate(
                        user_id=user_id,
                        source=self.provider_name,
                        recorded_at=now,
                        value=new_height,
                        series_type=PERSONAL_INFO_SERIES["height"],
                    )
                )

        counts = WriteCounts(0, 0)
        if samples:
            counts = timeseries_service.bulk_create_samples(db, samples)
            db.commit()
        return counts

    # -------------------------------------------------------------------------
    # Daily Vo2 Data
    # -------------------------------------------------------------------------

    def get_vo2_data(
        self,
        db: DbSession,
        user_id: UUID,
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]:
        """Fetch daily Vo2 data from Oura API."""
        params = {
            "start_date": start_time.strftime("%Y-%m-%d"),
            "end_date": end_time.strftime("%Y-%m-%dT23:59:59"),
        }
        return self._paginate(db, user_id, "/v2/usercollection/vO2_max", params)

    def save_vo2_data(
        self,
        db: DbSession,
        user_id: UUID,
        raw_data: list[dict[str, Any]],
        log_ctx: LogContext | None = None,
    ) -> WriteCounts:
        """Save Vo2 data as SeriesSample."""
        provider_user_id, trace_id = log_ctx or LogContext()
        samples: list[TimeSeriesSampleCreate] = []
        for item in raw_data:
            vo2_max = item.get("vo2_max")
            timestamp = item.get("timestamp")
            if not vo2_max or not timestamp:
                continue

            try:
                recorded_at = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
                samples.append(
                    TimeSeriesSampleCreate(
                        user_id=user_id,
                        source=self.provider_name,
                        recorded_at=recorded_at,
                        value=Decimal(str(vo2_max)),
                        series_type=SeriesType.vo2_max,
                        period=CalendarPeriod.of_date(item["day"], offset_of(recorded_at)) if item.get("day") else None,
                    )
                )
            except Exception as e:
                logger.warning(
                    "Failed to save Vo2 data",
                    action="oura_vo2_save_error",
                    error=str(e),
                    user_id=str(user_id),
                    provider_user_id=provider_user_id,
                    trace_id=trace_id,
                )

        counts = WriteCounts(0, 0)
        if samples:
            counts = timeseries_service.bulk_create_samples(db, samples)
            db.commit()
        return counts

    # -------------------------------------------------------------------------
    # Combined Load
    # -------------------------------------------------------------------------

    def load_and_save_all(
        self,
        db: DbSession,
        user_id: UUID,
        start_time: datetime | str | None = None,
        end_time: datetime | str | None = None,
        is_first_sync: bool = False,
    ) -> Sync247Result:
        """Load and save all 247 data types.

        Args:
            db: Database session
            user_id: User UUID
            start_time: Start of date range (defaults to 30 days ago)
            end_time: End of date range (defaults to now)
            is_first_sync: Whether this is the first sync (unused, for API compatibility)
        """
        start_time, end_time = self.resolve_window(start_time, end_time)

        tasks: dict[str, Callable[[], WriteCounts | int]] = {
            "activity": lambda: self.save_activity_data(
                db,
                user_id,
                self.normalize_activity_samples(self.get_activity_samples(db, user_id, start_time, end_time), user_id),
            ),
            "cardiovascular_age": lambda: self.save_cardiovascular_age_data(
                db,
                user_id,
                self.normalize_cardiovascular_age_samples(
                    self.get_cardiovascular_age_samples(db, user_id, start_time, end_time), user_id
                ),
            ),
            "readiness": lambda: self.save_readiness_data(
                db,
                user_id,
                self.normalize_readiness(self.get_readiness_data(db, user_id, start_time, end_time), user_id),
            ),
            "sleep": lambda: self.save_sleep_data(
                db, user_id, self.normalize_sleeps(self.get_sleep_data(db, user_id, start_time, end_time), user_id)
            ),
            "sleep_score": lambda: self.save_daily_sleep_scores(
                db,
                user_id,
                self.normalize_daily_sleep_scores(
                    self.get_daily_sleep_score_data(db, user_id, start_time, end_time), user_id
                ),
            ),
            "spo2": lambda: self.save_spo2_data(db, user_id, self.get_spo2_data(db, user_id, start_time, end_time)),
            "personal_info": lambda: self.save_personal_info(db, user_id, self.get_personal_info(db, user_id)),
            "vo2_max": lambda: self.save_vo2_data(db, user_id, self.get_vo2_data(db, user_id, start_time, end_time)),
        }

        run = self.sync_run(db, user_id)
        for data_type, fn in tasks.items():
            with run.step(data_type) as step:
                step.record(fn())

        # Heart rate is not one request: it walks the window a chunk at a time, so it records one step per
        # chunk instead of a single step for the whole window.
        self.save_heart_rate_window(run, db, user_id, start_time, end_time)

        run.log_summary()
        return run.result

    # -------------------------------------------------------------------------
    # Base class stubs — these abstract methods don't map to Oura's API.
    # Oura uses provider-specific endpoints (readiness, daily_activity, etc.)
    # rather than the generic recovery/daily_activity_statistics shape the base
    # class assumes. Implemented as no-ops to satisfy ABC instantiation.
    # -------------------------------------------------------------------------

    def normalize_sleep(self, raw_sleep: dict, user_id: UUID) -> dict:
        return {}

    def get_recovery_data(self, db: DbSession, user_id: UUID, start_time: datetime, end_time: datetime) -> list[dict]:
        return []

    def normalize_recovery(self, raw_recovery: dict, user_id: UUID) -> dict:
        return {}

    def get_daily_activity_statistics(
        self, db: DbSession, user_id: UUID, start_date: datetime, end_date: datetime
    ) -> list[dict]:
        return []

    def normalize_daily_activity(self, raw_stats: dict, user_id: UUID) -> dict:
        return {}
