from typing import ClassVar

from sqlalchemy.orm import Mapped

from app.mappings import FKEventRecord, str_32
from app.schemas.enums import EventCategory

from .event_record_detail import DetailType, EventRecordDetail


class SymptomDetails(EventRecordDetail):
    """One symptom the user logged in Apple Health.

    The symptom (`SymptomType`) is the record's `type`. `value` is its severity, presence or
    appetite change; `not_present` means the user logged that they do not have it.
    """

    __tablename__ = "symptom_details"

    detail_type: ClassVar[DetailType] = EventCategory.SYMPTOM
    record_id: Mapped[FKEventRecord]

    value: Mapped[str_32 | None]
