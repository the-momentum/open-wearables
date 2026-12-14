from datetime import datetime

from sqlalchemy import String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import BaseDbModel
from app.mappings import (
    FKDataSource,
    FKSeriesTypeDefinition,
    numeric_unbounded,
    str_10,
    str_100,
)


class SeriesSample(BaseDbModel):
    """Unified time-series data points for device metrics (heart rate, steps, energy, etc.)."""

    __tablename__ = "series_sample"
    __table_args__ = (
        UniqueConstraint(
            "data_source_id",
            "series_type_definition_id",
            "recorded_at",
            "entry_key",
            name="uq_series_sample_source_type_time_entry",
        ),
    )
    # No primary key in the table: the unique key identifies a row, the ORM maps it as one.
    __mapper_args__ = {"primary_key": ("data_source_id", "series_type_definition_id", "recorded_at", "entry_key")}

    external_id: Mapped[str_100 | None]
    # The provider's id on food and water items, so several items at one instant keep their own rows. Empty
    # elsewhere, where a later value replaces the stored one.
    entry_key: Mapped[str] = mapped_column(String(100), default="", server_default="")
    data_source_id: Mapped[FKDataSource]
    recorded_at: Mapped[datetime]
    zone_offset: Mapped[str_10 | None]
    window_seconds: Mapped[int | None]
    value: Mapped[numeric_unbounded]
    series_type_definition_id: Mapped[FKSeriesTypeDefinition]
    created_at = None  # ty: ignore[invalid-assignment]
