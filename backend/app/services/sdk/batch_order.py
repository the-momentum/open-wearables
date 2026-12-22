"""Keeps an SDK batch that runs late from undoing what the device sent after it.

A retry or a requeue can run a batch hours after a newer one went in. While an older batch is still open, each
newer one leaves on its record the ranges it replaced and the samples it wrote, and the older one works around them.
"""

from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from app.schemas.enums import SeriesType

type TimeRange = tuple[datetime, datetime]  # start included, end not
type SampleKey = tuple[UUID, datetime]  # data source and time, within one series

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_TICK = timedelta(microseconds=1)


class SeriesWrites:
    """Per series, the ranges batches replaced in full and the samples they wrote."""

    def __init__(self) -> None:
        self._replaced: dict[str, list[TimeRange]] = {}
        self._samples: dict[str, set[SampleKey]] = {}

    def __bool__(self) -> bool:
        return bool(self._replaced or self._samples)

    def add_replaced(self, series_type: SeriesType, start: datetime, end: datetime) -> None:
        self._replaced.setdefault(series_type.value, []).append((start, end))

    def add_sample(self, series_type: SeriesType, key: SampleKey) -> None:
        self._samples.setdefault(series_type.value, set()).add(key)

    def decides(self, series_type: SeriesType, key: SampleKey) -> bool:
        """Whether an older batch must leave this sample as it is: written since, or in a range replaced since."""
        replaced = self._replaced.get(series_type.value, [])
        return key in self._samples.get(series_type.value, ()) or any(start <= key[1] < end for start, end in replaced)

    def not_replaced(self, series_type: SeriesType, start: datetime, end: datetime) -> list[TimeRange]:
        """The parts of ``[start, end)`` outside the replaced ranges."""
        free = []
        for taken_start, taken_end in sorted(self._replaced.get(series_type.value, [])):
            if start >= end:
                break
            if start < taken_start:
                free.append((start, min(taken_start, end)))
            start = max(start, taken_end)
        if start < end:
            free.append((start, end))
        return free

    def samples_between(self, series_type: SeriesType, start: datetime, end: datetime) -> list[SampleKey]:
        return [key for key in self._samples.get(series_type.value, ()) if start <= key[1] < end]

    def to_json(self) -> dict[str, Any]:
        """Times as microseconds since 1970, grouped by source: a batch can hold thousands of samples."""
        samples: dict[str, dict[str, list[int]]] = {}
        for series, keys in self._samples.items():
            by_source = samples.setdefault(series, {})
            for source_id, at in sorted(keys):
                by_source.setdefault(str(source_id), []).append(_to_micros(at))
        return {
            "replaced": {
                series: [[_to_micros(start), _to_micros(end)] for start, end in ranges]
                for series, ranges in self._replaced.items()
            },
            "samples": samples,
        }

    @classmethod
    def from_json(cls, records: Iterable[dict[str, Any]]) -> "SeriesWrites":
        """The writes of several batches together."""
        writes = cls()
        for record in records:
            for series, ranges in record["replaced"].items():
                writes._replaced.setdefault(series, []).extend(
                    (_from_micros(start), _from_micros(end)) for start, end in ranges
                )
            for series, by_source in record["samples"].items():
                writes._samples.setdefault(series, set()).update(
                    (UUID(source_id), _from_micros(at)) for source_id, times in by_source.items() for at in times
                )
        return writes


def _to_micros(at: datetime) -> int:
    return (at - _EPOCH) // _TICK


def _from_micros(micros: int) -> datetime:
    return _EPOCH + micros * _TICK
