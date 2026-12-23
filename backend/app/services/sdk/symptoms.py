"""Symptom records from the mobile SDKs, normalized to SymptomDetailCreate."""

from uuid import UUID

from app.constants.series_types.sdk.symptoms import SDK_SYMPTOM_VALUES
from app.schemas.model_crud.activities import SymptomDetailCreate
from app.schemas.providers.mobile_sdk.sync_request import MetricRecord

from .reproductive_health import normalized_value


def symptom_detail(record: MetricRecord, record_id: UUID) -> SymptomDetailCreate:
    """The detail of one symptom record. `not_present` is kept: the user logged that they do not have it."""
    return SymptomDetailCreate(record_id=record_id, value=normalized_value(record, SDK_SYMPTOM_VALUES))
