from datetime import datetime
from uuid import UUID

from sqlalchemy import Index, false
from sqlalchemy.orm import Mapped, mapped_column

from app.database import BaseDbModel
from app.mappings import FKUser, PrimaryKey, int_zero, json_object, str_32, str_64
from app.schemas.enums import SdkBatchStatus


class SdkBatch(BaseDbModel):
    """One SDK upload batch the API accepted with 202, kept until it is ingested or given up on.

    Written before the 202 goes out, so a batch the worker never finished stays visible here.
    Only a batch with a payload_ref (SDK_PAYLOAD_S3_OFFLOAD, or RAW_PAYLOAD_STORAGE=s3) can be
    requeued: an inline body lives in the broker message alone.

    Ingested means the batch's own transaction committed. Sleep the importer could not save
    because the user's sleep lock was busy is handed to a separate task and can still be lost
    after that, as can live sleep that waits in Redis for finalization.
    """

    __tablename__ = "sdk_batch"
    __table_args__ = (
        # The requeue sweep and the purge both select by status and age.
        Index("ix_sdk_batch_status_updated_at", "status", "updated_at"),
        # Deleting a user cascades here; also serves per-user lookups.
        Index("ix_sdk_batch_user_created_at", "user_id", "created_at"),
    )

    # The batch_id the API logs and hands to the task.
    id: Mapped[PrimaryKey[UUID]]
    user_id: Mapped[FKUser]
    provider: Mapped[str_64]
    status: Mapped[SdkBatchStatus]
    # s3://bucket/key of the stored body (offloaded or archived); NULL when only the broker message holds it.
    payload_ref: Mapped[str | None]
    sync_session_id: Mapped[str | None]
    sync_type: Mapped[str_32 | None]
    # How often the sweep queued the batch again after it went quiet.
    requeues: Mapped[int_zero]
    error: Mapped[str | None]
    # Set when the user disconnected after the batch arrived: its data still goes in, the connection stays revoked.
    connection_revoked: Mapped[bool] = mapped_column(default=False, server_default=false())
    # What the batch wrote (SeriesWrites), saved with its samples while an older batch is open, for that one to keep.
    written: Mapped[json_object | None]
    updated_at: Mapped[datetime]
