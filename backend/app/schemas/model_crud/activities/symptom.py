from pydantic import Field

from .event_record_detail import EventRecordDetailCreate


class SymptomDetailCreate(EventRecordDetailCreate):
    value: str | None = Field(default=None, max_length=32)
