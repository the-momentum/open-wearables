"""Keeps an SDK batch that runs late from undoing what the device sent after it.

A retry or a requeue can run a batch hours after a newer one went in. Each batch leaves on its record what it
wrote per series, and an older batch works around that.
"""

from collections.abc import Collection, Iterable
from datetime import datetime, timedelta
from typing import NamedTuple

from app.schemas.enums import SeriesType
from app.schemas.model_crud.activities import TimeSeriesSampleCreate

type TimeRange = tuple[datetime, datetime]  # start included, end not

# The finest step of a stored timestamp, to turn the last sample's time into an excluded end
_TICK = timedelta(microseconds=1)


class SampleSplit[SampleT: TimeSeriesSampleCreate](NamedTuple):
    write: list[SampleT]
    # Newer batches wrote around these times, so what is stored wins
    write_if_missing: list[SampleT]


class SeriesWrites:
    """Per series, the ranges batches replaced in full and the ranges their samples span."""

    def __init__(self) -> None:
        self._replaced: dict[str, list[TimeRange]] = {}
        self._spans: dict[str, list[TimeRange]] = {}

    def add_replaced(self, series_type: SeriesType, start: datetime, end: datetime) -> None:
        self._replaced.setdefault(series_type.value, []).append((start, end))

    def add_samples(self, samples: Iterable[TimeSeriesSampleCreate]) -> None:
        """One range per series, from its first to its last sample."""
        spans: dict[str, TimeRange] = {}
        for sample in samples:
            at = sample.recorded_at
            first, end = spans.get(sample.series_type.value, (at, at))
            spans[sample.series_type.value] = (min(first, at), max(end, at + _TICK))
        for series, span in spans.items():
            self._spans.setdefault(series, []).append(span)

    def outside(self, series_type: SeriesType, start: datetime, end: datetime) -> list[TimeRange]:
        """The parts of ``[start, end)`` these batches neither replaced nor wrote samples around."""
        free = []
        for taken_start, taken_end in sorted(
            [*self._replaced.get(series_type.value, []), *self._spans.get(series_type.value, [])]
        ):
            if start >= end:
                break
            if start < taken_start:
                free.append((start, min(taken_start, end)))
            start = max(start, taken_end)
        if start < end:
            free.append((start, end))
        return free

    def split[SampleT: TimeSeriesSampleCreate](self, samples: Collection[SampleT]) -> SampleSplit[SampleT]:
        """An older batch's samples, without those in a range replaced since: the device deleted or resent them."""
        result: SampleSplit[SampleT] = SampleSplit([], [])
        for sample in samples:
            series = sample.series_type.value
            if _within(self._replaced.get(series, []), sample.recorded_at):
                continue
            if _within(self._spans.get(series, []), sample.recorded_at):
                result.write_if_missing.append(sample)
            else:
                result.write.append(sample)
        return result

    def to_json(self) -> dict[str, dict[str, list[list[str]]]]:
        return {
            name: {
                series: [[start.isoformat(), end.isoformat()] for start, end in ranges]
                for series, ranges in held.items()
            }
            for name, held in (("replaced", self._replaced), ("spans", self._spans))
        }

    @classmethod
    def from_json(cls, records: Iterable[dict[str, dict[str, list[list[str]]]]]) -> "SeriesWrites":
        """The writes of several batches together."""
        writes = cls()
        for record in records:
            for name, held in (("replaced", writes._replaced), ("spans", writes._spans)):
                for series, ranges in record.get(name, {}).items():
                    held.setdefault(series, []).extend(
                        (datetime.fromisoformat(start), datetime.fromisoformat(end)) for start, end in ranges
                    )
        return writes


def _within(ranges: list[TimeRange], at: datetime) -> bool:
    return any(start <= at < end for start, end in ranges)
