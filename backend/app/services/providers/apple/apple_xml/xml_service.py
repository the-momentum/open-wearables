from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, BinaryIO, Generator
from uuid import UUID, uuid4
from xml.etree import ElementTree as ET

from app.config import settings
from app.constants.series_types.sdk import SleepPhase, get_series_type_from_metric_type
from app.constants.workout_types import get_unified_apple_workout_type_xml
from app.schemas.enums import EventCategory, SeriesType, daily_total_flag, get_series_type_unit
from app.schemas.model_crud.activities import (
    EventRecordCreate,
    EventRecordDetailCreate,
    EventRecordMetrics,
    HeartRateSampleCreate,
    StepSampleCreate,
    TimeSeriesSampleCreate,
)
from app.schemas.providers.apple.apple_xml import XMLParseStats
from app.schemas.providers.mobile_sdk import (
    SleepRecord,
    SourceInfo,
    SyncRequest,
    SyncRequestData,
)
from app.utils.dates import window_seconds
from app.utils.structured_logging import get_logger
from app.utils.units import EnergyUnit, LengthUnit, UnitConverter

logger = get_logger(__name__)

_ENERGY_SERIES = {
    "hkquantitytypeidentifieractiveenergyburned": SeriesType.active_energy,
    "hkquantitytypeidentifierbasalenergyburned": SeriesType.basal_energy,
}

# A workout statistic past this is a corrupt export rather than a real measurement: int() on
# such a sum builds an integer of millions of bits and the km-to-meter conversion overflows.
# The stored columns have their own limits, checked where the totals are formed.
MAX_STAT_SUM = Decimal("1e12")
MAX_DISTANCE_M = Decimal("10000000")  # distance is numeric(10, 3), in meters
MAX_STEPS = 2_147_483_647  # steps_count is int4


class XMLService:
    def __init__(self, source: str | Path | BinaryIO):
        self.xml_source = source
        self.chunk_size: int = settings.xml_chunk_size
        self.stats: XMLParseStats = XMLParseStats()

    DATE_FIELDS: tuple[str, ...] = ("startDate", "endDate", "creationDate")
    RECORD_COLUMNS: tuple[str, ...] = (
        "type",
        "sourceVersion",
        "sourceName",
        "device",
        "startDate",
        "endDate",
        "creationDate",
        "unit",
        "value",
        "textValue",
    )
    WORKOUT_COLUMNS: tuple[str, ...] = (
        "type",
        "duration",
        "durationUnit",
        "sourceName",
        "startDate",
        "endDate",
    )
    WORKOUT_STATS_COLUMNS: tuple[str, ...] = (
        "type",
        "startDate",
        "endDate",
        "sum",
        "average",
        "maximum",
        "minimum",
        "unit",
    )
    SLEEP_VALUE_TO_STAGE: dict[str, SleepPhase] = {
        "HKCategoryValueSleepAnalysisAsleepCore": SleepPhase.ASLEEP_LIGHT,
        "HKCategoryValueSleepAnalysisAsleepDeep": SleepPhase.ASLEEP_DEEP,
        "HKCategoryValueSleepAnalysisAsleepREM": SleepPhase.ASLEEP_REM,
        "HKCategoryValueSleepAnalysisAwake": SleepPhase.AWAKE,
        "HKCategoryValueSleepAnalysisInBed": SleepPhase.IN_BED,
        "HKCategoryValueSleepAnalysisAsleep": SleepPhase.SLEEPING,
        "HKCategoryValueSleepAnalysisAsleepUnspecified": SleepPhase.SLEEPING,
    }

    def _parse_date_fields(self, document: dict[str, Any]) -> dict[str, Any]:
        for date_field in self.DATE_FIELDS:
            if date_field in document:
                try:
                    document[date_field] = datetime.strptime(document[date_field], "%Y-%m-%d %H:%M:%S %z")
                except ValueError as e:
                    raise ValueError(f"Invalid date format for field {date_field}: {document[date_field]}") from e
        return document

    def _parse_decimal_value(self, raw_value: str | None, metric_type: str) -> Decimal | None:
        """Safely parse a decimal value from string.

        Returns None if the value cannot be parsed, logging a warning with context.
        """
        if raw_value is None:
            logger.debug("Missing value for metric type", provider="apple_xml", metric_type=metric_type)
            return None

        # Handle empty strings
        if not raw_value.strip():
            logger.debug("Empty value for metric type", provider="apple_xml", metric_type=metric_type)
            return None

        try:
            return Decimal(raw_value)
        except InvalidOperation:
            logger.warning(
                "Invalid decimal value for metric type (conversion syntax error)",
                provider="apple_xml",
                metric_type=metric_type,
            )
            return None
        except (ValueError, ArithmeticError) as e:
            logger.warning(
                "Failed to parse decimal value for metric type",
                provider="apple_xml",
                metric_type=metric_type,
                error=str(e),
            )
            return None

    def _extract_device_info(self, raw_source: str | None) -> SourceInfo:
        """
        Extract device information from source info.
        Example device string: device="<<HKDevice: 0x66aaba640>,
          name:Apple Watch, manufacturer:Apple Inc., model:Watch,
          hardware:Watch6,12, software:26.2, creation date:2026-01-15 22:56:09 +0000>"
        Mobile SDK extracts more info about device, but XML exposes
          only the fields above.
        """
        if not raw_source:
            return SourceInfo()

        source_list = raw_source.strip("<>").split(", ")
        raw_fields: dict[str, str] = {}
        for part in source_list:
            if ":" not in part:
                continue
            key, value = part.split(":", maxsplit=1)
            raw_fields[key.strip()] = value.strip()

        return SourceInfo(
            name=raw_fields.get("name"),
            device_model=raw_fields.get("model"),
            device_manufacturer=raw_fields.get("manufacturer"),
            device_hardware_version=raw_fields.get("hardware"),
            device_software_version=raw_fields.get("software"),
        )

    def _normalize_sleep_record(self, document: dict[str, Any]) -> SleepRecord | None:
        """Normalize a sleep record."""
        stage = self.SLEEP_VALUE_TO_STAGE.get(str(document.get("value")))
        if stage is None:
            return None

        start_date = datetime.fromisoformat(str(document.get("startDate")))
        end_date = datetime.fromisoformat(str(document.get("endDate")))

        source_info = self._extract_device_info(document.get("device", ""))

        return SleepRecord(
            id=None,
            parentId=None,
            stage=stage,
            startDate=start_date,
            endDate=end_date,
            source=source_info,
        )

    def _create_record(
        self,
        document: dict[str, Any],
        user_id: UUID,
    ) -> HeartRateSampleCreate | StepSampleCreate | TimeSeriesSampleCreate | None:
        """Create a time series record from an XML document.

        Returns None if the record cannot be created (unsupported type, invalid value, etc.)
        """
        metric_type = document.get("type", "")
        series_type = get_series_type_from_metric_type(metric_type)

        # Skip unsupported metric types early (this is normal, not an error)
        if series_type is None:
            return None

        # Parse the value - skip record if invalid
        value = self._parse_decimal_value(document.get("value"), metric_type)
        if value is None:
            self.stats.records.skip(f"invalid_value:{metric_type}")
            return None

        # Parse date fields
        try:
            document = self._parse_date_fields(document)
        except ValueError as e:
            logger.warning(
                "Failed to parse date for metric type",
                provider="apple_xml",
                metric_type=metric_type,
                error=str(e),
            )
            self.stats.records.skip(f"invalid_date:{metric_type}")
            return None

        # Check required date field
        if "startDate" not in document:
            logger.warning("Missing startDate for metric type", provider="apple_xml", metric_type=metric_type)
            self.stats.records.skip(f"missing_startDate:{metric_type}")
            return None

        # Apple exports values in the user's display unit (km, lb, mmol/L, degF...); one in a unit that
        # can't be converted to the series unit is skipped rather than stored in the wrong unit.
        raw_unit = document.get("unit")
        if raw_unit is not None:
            converted = UnitConverter.to_series_unit(series_type, value, raw_unit)
            if converted is None:
                self.stats.records.skip(f"unconvertible_unit:{series_type.value}:{raw_unit}")
                return None
            value = converted

        # HealthKit's "%" is a 0-1 fraction while percent series hold 0-100. Kept here
        # rather than as a "%" unit alias, since Health Connect reports "%" as 0-100.
        if raw_unit == "%" and get_series_type_unit(series_type) == "percent":
            value *= 100

        device_info = self._extract_device_info(document.get("device", ""))

        sample = TimeSeriesSampleCreate(
            user_id=user_id,
            source="apple_health_xml",
            device_model=device_info.device_model,
            software_version=device_info.device_software_version,
            recorded_at=document["startDate"],
            window_seconds=window_seconds(document["startDate"], document.get("endDate")),
            value=value,
            series_type=series_type,
            is_daily_total=daily_total_flag(series_type, is_daily=False),
        )

        match series_type:
            case SeriesType.heart_rate:
                return HeartRateSampleCreate(**sample.model_dump())
            case SeriesType.steps:
                return StepSampleCreate(**sample.model_dump())
            case _:
                return sample

    def _create_workout(
        self,
        document: dict[str, Any],
        user_id: UUID,
        metrics: EventRecordMetrics | None = None,
    ) -> tuple[EventRecordCreate, EventRecordDetailCreate]:
        document = self._parse_date_fields(document)

        workout_id = uuid4()
        raw_type = document.pop("workoutActivityType")

        workout_type = get_unified_apple_workout_type_xml(raw_type)

        device_info = self._extract_device_info(document.get("device", ""))

        duration_seconds = int((document["endDate"] - document["startDate"]).total_seconds())

        record = EventRecordCreate(
            category=EventCategory.WORKOUT,
            type=workout_type.value,
            source_name=document["sourceName"],
            device_model=device_info.device_model,
            software_version=device_info.device_software_version,
            duration_seconds=duration_seconds,
            start_datetime=document["startDate"],
            end_datetime=document["endDate"],
            external_id=None,
            id=workout_id,
            source="apple_health_xml",
            user_id=user_id,
        )

        actual_metrics = metrics if metrics is not None else self._init_metrics()
        detail = EventRecordDetailCreate(
            record_id=workout_id,
            **actual_metrics,
        )

        return record, detail

    def _init_metrics(self) -> EventRecordMetrics:
        return {
            "energy_burned": None,
            "heart_rate_min": None,
            "heart_rate_max": None,
            "heart_rate_avg": None,
            "steps_count": None,
        }

    def _decimal_from_stat(self, value: str | None) -> Decimal | None:
        if value is None:
            return None
        try:
            return Decimal(str(value))
        except (ValueError, ArithmeticError):
            return None

    def _update_metrics_from_stat(self, metrics: EventRecordMetrics, statistic: dict[str, Any]) -> None:
        stat_type = statistic.get("type", "")
        if not stat_type:
            return
        lowered = stat_type.lower()

        min_value = self._decimal_from_stat(statistic.get("minimum"))
        max_value = self._decimal_from_stat(statistic.get("maximum"))
        avg_value = self._decimal_from_stat(statistic.get("average"))

        if "heart" in lowered:
            if min_value is not None:
                metrics["heart_rate_min"] = int(min_value)
            if max_value is not None:
                metrics["heart_rate_max"] = int(max_value)
            if avg_value is not None:
                metrics["heart_rate_avg"] = avg_value

        # Distance and steps reach a workout only through WorkoutStatistics sums: the export
        # reports them in the user's display unit (km, mi) and as plain counts. Summed like the
        # energy statistics below, so a workout spread over several statistics keeps its total.
        stat_sum = self._decimal_from_stat(statistic.get("sum"))
        stat_unit = statistic.get("unit")
        if stat_sum is not None and (
            not stat_sum.is_finite() or stat_sum > MAX_STAT_SUM or stat_sum < -MAX_STAT_SUM
        ):
            logger.warning(
                "Workout statistic left out, its sum is not a usable number",
                provider="apple_xml",
                task="process_xml_upload",
                sum=str(stat_sum),
            )
            stat_sum = None
        if stat_sum is not None and "distance" in lowered:
            distance = UnitConverter.convert_raw(stat_sum, stat_unit, LengthUnit.m) if stat_unit is not None else None
            stored_distance = metrics.get("distance")
            if distance is not None and stored_distance is not None:
                distance += stored_distance
            if distance is None or not 0 <= distance < MAX_DISTANCE_M:
                logger.warning(
                    "Workout distance left out, its unit is unusable or the total is past the stored range",
                    provider="apple_xml",
                    task="process_xml_upload",
                    unit=stat_unit,
                )
            else:
                metrics["distance"] = distance
        elif stat_sum is not None and "stepcount" in lowered:
            steps = int(stat_sum)
            stored_steps = metrics.get("steps_count")
            if stored_steps is not None:
                steps += stored_steps
            if 0 <= steps <= MAX_STEPS:
                metrics["steps_count"] = steps
            else:
                logger.warning(
                    "Workout steps left out, the total is past the stored range",
                    provider="apple_xml",
                    task="process_xml_upload",
                )

        # Summed across the energy statistics, and left unset when the export reports none
        energy = self._decimal_from_stat(statistic.get("sum")) if "energyburned" in lowered else None
        raw_unit = statistic.get("unit")
        if energy is not None and raw_unit is not None:
            energy = UnitConverter.convert_raw(energy, raw_unit, EnergyUnit.kcal)
            if energy is None:
                logger.warning(
                    "Workout energy in an unconvertible unit left out",
                    provider="apple_xml",
                    task="process_xml_upload",
                    unit=raw_unit,
                )
        if energy is not None:
            current = metrics["energy_burned"]
            metrics["energy_burned"] = energy if current is None else current + energy
            series = _ENERGY_SERIES.get(lowered)
            previous = metrics.get("energy_series")
            if current is None:
                metrics["energy_series"] = series
            elif {previous, series} == {SeriesType.active_energy, SeriesType.basal_energy}:
                metrics["energy_series"] = SeriesType.total_energy
            else:
                metrics["energy_series"] = None

    def _wrap_sleep_data(self, sleep_records: list[SleepRecord]) -> SyncRequest:
        """Wrap sleep data in a SyncRequest
        to be sent to the handle_sleep_data function."""
        return SyncRequest(
            provider="apple_health_xml",
            sdkVersion="n/a",
            syncTimestamp=datetime.now(),
            data=SyncRequestData(
                sleep=sleep_records,
                records=[],
                workouts=[],
            ),
        )

    def parse_xml(
        self,
        user_id: str,
    ) -> Generator[
        tuple[
            list[TimeSeriesSampleCreate],
            list[tuple[EventRecordCreate, EventRecordDetailCreate]],
            SyncRequest,
        ],
        None,
        None,
    ]:
        """
        Parses the XML file and yields tuples of workouts and statistics.
        Extracts attributes from each Record/Workout element.

        Invalid records are skipped with warnings logged. Stats are tracked
        and can be accessed via self.stats after parsing.

        Args:
            user_id: User ID to associate with parsed records
        """
        time_series_records: list[TimeSeriesSampleCreate] = []
        workouts: list[tuple[EventRecordCreate, EventRecordDetailCreate]] = []
        sleep_records: list[SleepRecord] = []

        uuid_user = UUID(user_id)

        # Reset stats for this parse run
        self.stats = XMLParseStats()

        for event, elem in ET.iterparse(self.xml_source, events=("end",)):
            if elem.tag == "Record" and event == "end":
                if len(workouts) + len(time_series_records) + len(sleep_records) >= self.chunk_size:
                    logger.info(
                        "Yielding chunk",
                        provider="apple_xml",
                        record_count=len(time_series_records),
                        workout_count=len(workouts),
                        sleep_count=len(sleep_records),
                        skipped_records=self.stats.records.skipped,
                        skipped_workouts=self.stats.workouts.skipped,
                        skipped_sleep=self.stats.sleep.skipped,
                    )
                    sync_request = self._wrap_sleep_data(sleep_records)
                    yield time_series_records, workouts, sync_request
                    time_series_records = []
                    workouts = []
                    sleep_records = []

                try:
                    record: dict[str, Any] = elem.attrib.copy()

                    # Handle sleep records
                    if record.get("type") == "HKCategoryTypeIdentifierSleepAnalysis":
                        sleep_record = self._normalize_sleep_record(record)
                        if sleep_record is not None:
                            sleep_records.append(sleep_record)
                            self.stats.sleep.mark_processed()
                        else:
                            logger.warning(
                                "Skipping sleep record with unsupported stage",
                                provider="apple_xml",
                                sleep_stage=record.get("value"),
                            )
                            self.stats.sleep.skip(f"unknown_sleep_stage:{record.get('value')}")
                        elem.clear()
                        continue

                    record_create = self._create_record(record, uuid_user)
                    if record_create is not None:
                        time_series_records.append(record_create)
                        self.stats.records.mark_processed()
                except Exception as e:
                    # Catch any unexpected errors to prevent entire import from failing
                    metric_type = elem.attrib.get("type", "unknown")
                    logger.warning(
                        "Unexpected error parsing record - skipping",
                        provider="apple_xml",
                        metric_type=metric_type,
                        error=str(e),
                    )
                    self.stats.records.skip(f"unexpected_error:{type(e).__name__}")
                finally:
                    elem.clear()

            elif elem.tag == "Workout" and event == "end":
                if len(workouts) + len(time_series_records) >= self.chunk_size:
                    logger.info(
                        "Yielding chunk",
                        provider="apple_xml",
                        record_count=len(time_series_records),
                        workout_count=len(workouts),
                        skipped_records=self.stats.records.skipped,
                        skipped_workouts=self.stats.workouts.skipped,
                    )
                    sync_request = self._wrap_sleep_data(sleep_records)
                    yield time_series_records, workouts, sync_request
                    time_series_records = []
                    workouts = []
                    sleep_records = []

                try:
                    workout_data: dict[str, Any] = elem.attrib.copy()
                    metrics = self._init_metrics()
                    for stat in elem:
                        if stat.tag != "WorkoutStatistics":
                            continue
                        statistic = stat.attrib.copy()
                        self._update_metrics_from_stat(metrics, statistic)
                    workout_record, workout_detail = self._create_workout(workout_data, uuid_user, metrics)
                    workouts.append((workout_record, workout_detail))
                    self.stats.workouts.mark_processed()
                except Exception as e:
                    # Catch any unexpected errors to prevent entire import from failing
                    workout_type = elem.attrib.get("workoutActivityType", "unknown")
                    logger.warning(
                        "Unexpected error parsing workout - skipping",
                        provider="apple_xml",
                        workout_type=workout_type,
                        error=str(e),
                    )
                    self.stats.workouts.skip(f"unexpected_error:{type(e).__name__}")
                finally:
                    elem.clear()

        # yield remaining records and workout pairs
        logger.info(
            "Final chunk",
            provider="apple_xml",
            task="process_xml_upload",
            record_count=len(time_series_records),
            workout_count=len(workouts),
            sleep_count=len(sleep_records),
        )
        sync_request = self._wrap_sleep_data(sleep_records)
        yield time_series_records, workouts, sync_request

        # Log final stats
        self._log_parse_summary()

    def _log_parse_summary(self) -> None:
        """Log a summary of the parsing results."""
        total_records = self.stats.records.processed + self.stats.records.skipped
        total_workouts = self.stats.workouts.processed + self.stats.workouts.skipped
        total_sleep = self.stats.sleep.processed + self.stats.sleep.skipped

        logger.info(
            "XML parsing complete",
            provider="apple_xml",
            task="process_xml_upload",
            records_processed=self.stats.records.processed,
            total_records=total_records,
            workouts_processed=self.stats.workouts.processed,
            total_workouts=total_workouts,
            sleep_processed=self.stats.sleep.processed,
            total_sleep=total_sleep,
        )

        if self.stats.any_skipped():
            logger.warning(
                "Records, workouts, or sleep skipped during import",
                provider="apple_xml",
                task="process_xml_upload",
                skipped_records=self.stats.records.skipped,
                skipped_workouts=self.stats.workouts.skipped,
                skipped_sleep=self.stats.sleep.skipped,
            )

            # Log breakdown of skip reasons
            for type, reasons in self.stats.get_skip_summary().items():
                logger.warning(
                    "Skipped items during XML import",
                    provider="apple_xml",
                    task="process_xml_upload",
                    skip_type=type,
                    reasons=reasons,
                )
