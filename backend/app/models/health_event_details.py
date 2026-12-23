from typing import ClassVar

from sqlalchemy.orm import Mapped

from app.mappings import FKEventRecord, numeric_10_3, str_32
from app.schemas.enums import EventCategory

from .event_record_detail import DetailType, EventRecordDetail


class HealthEventDetails(EventRecordDetail):
    """One health event from Apple Health: a heart rate alert, a stand hour, a mindful session.

    The event (`HealthEventType`) is the record's `type`. `value` is its normalized category
    value; null for events whose presence is the whole signal.
    """

    __tablename__ = "health_event_details"

    detail_type: ClassVar[DetailType] = EventCategory.HEALTH_EVENT
    record_id: Mapped[FKEventRecord]

    value: Mapped[str_32 | None]
    # Heart rate and cardio fitness alerts: the limit that was crossed, in the unit HealthKit sent it in
    threshold: Mapped[numeric_10_3 | None]
    threshold_unit: Mapped[str_32 | None]
    # Audio events: the sound level measured, in dBASPL
    audio_level_db: Mapped[numeric_10_3 | None]
