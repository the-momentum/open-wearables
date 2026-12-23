from decimal import Decimal

from pydantic import Field

from .event_record_detail import EventRecordDetailCreate


class HealthEventDetailCreate(EventRecordDetailCreate):
    value: str | None = Field(default=None, max_length=32)
    threshold: Decimal | None = None
    threshold_unit: str | None = Field(default=None, max_length=32)
    audio_level_db: Decimal | None = None
