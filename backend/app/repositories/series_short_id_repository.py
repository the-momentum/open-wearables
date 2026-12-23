from datetime import datetime, timezone
from typing import NamedTuple, cast
from uuid import UUID

from sqlalchemy import CursorResult, text

from app.database import DbSession


class SourceShortIds(NamedTuple):
    id: UUID
    user_short_id: int
    source_short_id: int


class SampleKey(NamedTuple):
    """A sample's place in its source, in the order of the old unique index."""

    series_type_definition_id: int
    recorded_at: datetime


BEFORE_FIRST = SampleKey(-1, datetime.min.replace(tzinfo=timezone.utc))

_SOURCES = text("""
    SELECT d.id, u.short_id, d.short_id FROM data_source d JOIN "user" u ON u.id = d.user_id
    WHERE d.id > :after ORDER BY d.id LIMIT :limit
""")

_AFTER = "data_source_id = :source AND (series_type_definition_id, recorded_at) > (:type_id, :recorded_at)"

# The batch's last key, read off the old unique index without visiting the rows.
_BATCH_END = text(f"""
    SELECT series_type_definition_id, recorded_at FROM series_sample WHERE {_AFTER}
    ORDER BY series_type_definition_id, recorded_at OFFSET :limit - 1 LIMIT 1
""")

# Locks the batch in key order, as the series merge does, so a sync of the same source can't deadlock with it.
# A rewritten row no longer carries the bytes of the columns dropped before; a filled one is left alone.
_FILL = """
    WITH batch AS (
        SELECT ctid FROM series_sample WHERE {where} AND user_short_id IS NULL
        ORDER BY series_type_definition_id, recorded_at FOR UPDATE
    )
    UPDATE series_sample
    SET user_short_id = :user_short_id, source_short_id = :source_short_id, type_short_id = series_type_definition_id
    WHERE ctid = ANY(ARRAY(SELECT ctid FROM batch)) AND user_short_id IS NULL
"""
_FILL_UP_TO = text(
    _FILL.format(where=f"{_AFTER} AND (series_type_definition_id, recorded_at) <= (:end_type_id, :end_recorded_at)")
)
_FILL_REST = text(_FILL.format(where=_AFTER))


class SeriesShortIdRepository:
    def sources(self, db: DbSession, after: UUID, limit: int) -> list[SourceShortIds]:
        return [SourceShortIds(*row) for row in db.execute(_SOURCES, {"after": after, "limit": limit})]

    def fill_batch(
        self, db: DbSession, source: SourceShortIds, after: SampleKey, limit: int
    ) -> tuple[SampleKey | None, int]:
        """Fill the short ids of the source's next ``limit`` samples after ``after``. Returns the batch's last key,
        None once it reached the source's end, and the rows it rewrote."""
        params = {"source": source.id, "type_id": after.series_type_definition_id, "recorded_at": after.recorded_at}
        end = db.execute(_BATCH_END, {**params, "limit": limit}).one_or_none()
        end_key = SampleKey(*end) if end else None
        params |= {"user_short_id": source.user_short_id, "source_short_id": source.source_short_id}
        if end_key:
            params |= {"end_type_id": end_key.series_type_definition_id, "end_recorded_at": end_key.recorded_at}
        result = cast(CursorResult, db.execute(_FILL_UP_TO if end_key else _FILL_REST, params))
        return end_key, result.rowcount
