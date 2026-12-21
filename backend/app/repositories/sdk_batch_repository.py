from collections.abc import Collection
from datetime import datetime, timezone
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import delete, select, update

from app.database import DbSession
from app.models import SdkBatch
from app.schemas.enums import SdkBatchStatus


class ClaimedBatch(NamedTuple):
    batch_id: UUID
    user_id: UUID
    provider: str
    payload_ref: str
    sync_session_id: str | None
    sync_type: str | None


class SdkBatchRepository:
    """Every method commits: each change of a batch's state has to outlive the task that made it."""

    def create(
        self,
        db_session: DbSession,
        *,
        batch_id: UUID,
        user_id: UUID,
        provider: str,
        payload_ref: str | None,
        sync_session_id: str | None,
        sync_type: str | None,
    ) -> None:
        db_session.add(
            SdkBatch(
                id=batch_id,
                user_id=user_id,
                provider=provider,
                status=SdkBatchStatus.RECEIVED,
                payload_ref=payload_ref,
                sync_session_id=sync_session_id,
                sync_type=sync_type,
                updated_at=datetime.now(timezone.utc),
            )
        )
        db_session.commit()

    def get_status(self, db_session: DbSession, batch_id: UUID) -> SdkBatchStatus | None:
        return db_session.scalar(select(SdkBatch.status).where(SdkBatch.id == batch_id))

    def mark_ingested(self, db_session: DbSession, batch_id: UUID) -> None:
        # Whatever an earlier attempt recorded: the data is in now.
        db_session.execute(
            update(SdkBatch)
            .where(SdkBatch.id == batch_id)
            .values(status=SdkBatchStatus.INGESTED, error=None, updated_at=datetime.now(timezone.utc))
        )
        db_session.commit()

    def mark_failed(self, db_session: DbSession, batch_id: UUID, error: str) -> None:
        # A duplicate delivery failing after the batch went in must not undo that.
        db_session.execute(
            update(SdkBatch)
            .where(SdkBatch.id == batch_id, SdkBatch.status != SdkBatchStatus.INGESTED)
            .values(status=SdkBatchStatus.FAILED, error=error, updated_at=datetime.now(timezone.utc))
        )
        db_session.commit()

    def record_retry(self, db_session: DbSession, batch_id: UUID, error: str) -> None:
        """Note why an attempt failed. Touching updated_at keeps the sweep off a batch whose retry is pending."""
        db_session.execute(
            update(SdkBatch)
            .where(SdkBatch.id == batch_id, SdkBatch.status == SdkBatchStatus.RECEIVED)
            .values(error=error, updated_at=datetime.now(timezone.utc))
        )
        db_session.commit()

    def claim_stale(self, db_session: DbSession, cutoff: datetime, limit: int, max_requeues: int) -> list[ClaimedBatch]:
        """Requeueable batches nobody touched since the cutoff, claimed for one more delivery.

        A batch already requeued max_requeues times is marked failed instead and left out.
        Claiming bumps updated_at, so a second sweep running at the same time, or the next
        one, does not pick the same rows again before the delivery had a chance to run.
        """
        rows = list(
            db_session.scalars(
                select(SdkBatch)
                .where(
                    SdkBatch.status == SdkBatchStatus.RECEIVED,
                    SdkBatch.payload_ref.isnot(None),
                    SdkBatch.updated_at < cutoff,
                )
                .order_by(SdkBatch.updated_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            ).all()
        )
        now = datetime.now(timezone.utc)
        claimed = []
        for row in rows:
            row.updated_at = now
            if row.requeues >= max_requeues:
                row.status = SdkBatchStatus.FAILED
                row.error = f"Not ingested after {row.requeues} requeues; last error: {row.error or 'none'}"
            else:
                row.requeues += 1
                claimed.append(
                    ClaimedBatch(
                        row.id, row.user_id, row.provider, row.payload_ref or "", row.sync_session_id, row.sync_type
                    )
                )
        db_session.commit()
        return claimed

    def purge(self, db_session: DbSession, statuses: Collection[SdkBatchStatus], cutoff: datetime, limit: int) -> int:
        """Delete up to limit batches in one of statuses last touched before the cutoff."""
        stale_ids = (
            select(SdkBatch.id)
            .where(SdkBatch.status.in_(statuses), SdkBatch.updated_at < cutoff)
            .limit(limit)
            .scalar_subquery()
        )
        result = db_session.execute(delete(SdkBatch).where(SdkBatch.id.in_(stale_ids)))
        db_session.commit()
        return result.rowcount or 0  # ty: ignore[missing-attribute]


sdk_batch_repository = SdkBatchRepository()
