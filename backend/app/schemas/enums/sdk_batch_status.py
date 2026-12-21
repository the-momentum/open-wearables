from enum import StrEnum


class SdkBatchStatus(StrEnum):
    """Where one SDK upload batch stands after the API answered it with 202."""

    RECEIVED = "received"
    INGESTED = "ingested"
    FAILED = "failed"
