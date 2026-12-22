from collections.abc import Collection
from datetime import datetime, timezone
from typing import Any, NamedTuple
from uuid import UUID

from sqlalchemy import delete, exists, select, update
from sqlalchemy.orm import aliased

from app.database import DbSession
from app.models import SdkBatch
from app.repositories.data_source_repository import DataSourceRepository
from app.schemas.enums import ProviderName, SdkBatchStatus

# A batch in one of these takes no other outcome
CLOSED_BATCH_STATUSES = (SdkBatchStatus.INGESTED, SdkBatchStatus.DISCARDED)


class BatchState(NamedTuple):
    status: SdkBatchStatus
    connection_revoked: bool


class StaleBatches(NamedTuple):
    claimed: list["ClaimedBatch"]
    # Out of requeues and now failed
    given_up: list["ClaimedBatch"]


class ClaimedBatch(NamedTuple):
    batch_id: UUID
    user_id: UUID
    provider: str
    payload_ref: str
    sync_session_id: str | None
    sync_type: str | None


class SdkBatchRepository:
    """Every change but record_written commits: a batch's state has to outlive the task that made it."""

    def lock(self, db_session: DbSession, user_id: UUID, provider: str) -> None:
        """Serialize imports, disconnects and purges of one user and provider until the transaction ends. A state or
        a newer batch's writes read before taking it may already be out of date."""
        DataSourceRepository.lock_users(db_session, ProviderName(provider), {user_id})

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

    def get_state(self, db_session: DbSession, batch_id: UUID) -> BatchState | None:
        row = db_session.execute(
            select(SdkBatch.status, SdkBatch.connection_revoked).where(SdkBatch.id == batch_id)
        ).one_or_none()
        return BatchState(row.status, row.connection_revoked) if row else None

    def record_written(self, db_session: DbSession, batch_id: UUID, written: dict[str, Any]) -> None:
        """Left to the caller to commit, together with the samples it describes."""
        db_session.execute(update(SdkBatch).where(SdkBatch.id == batch_id).values(written=written))

    def has_older_open(self, db_session: DbSession, batch_id: UUID) -> bool:
        """Whether a batch the same user and provider sent before this one can still go in. A failed one can: its
        message may still be queued."""
        batch = aliased(SdkBatch)
        return bool(
            db_session.scalar(
                select(
                    exists().where(
                        batch.id == batch_id,
                        SdkBatch.user_id == batch.user_id,
                        SdkBatch.provider == batch.provider,
                        SdkBatch.created_at < batch.created_at,
                        SdkBatch.status.notin_(CLOSED_BATCH_STATUSES),
                    )
                )
            )
        )

    def written_since(self, db_session: DbSession, batch_id: UUID) -> list[dict[str, Any]]:
        """What the batches the same user and provider sent after this one have written so far."""
        batch = (
            select(SdkBatch.user_id, SdkBatch.provider, SdkBatch.created_at).where(SdkBatch.id == batch_id).subquery()
        )
        rows = db_session.scalars(
            select(SdkBatch.written).join(
                batch,
                (SdkBatch.user_id == batch.c.user_id)
                & (SdkBatch.provider == batch.c.provider)
                & (SdkBatch.created_at > batch.c.created_at),
            )
        )
        return [written for written in rows if written]

    def mark_connection_revoked(self, db_session: DbSession, user_id: UUID, provider: str) -> None:
        """Keep the batches that arrived before a disconnect from connecting the provider again."""
        self.lock(db_session, user_id, provider)
        db_session.execute(
            update(SdkBatch)
            .where(
                SdkBatch.user_id == user_id,
                SdkBatch.provider == provider,
                SdkBatch.status.notin_(CLOSED_BATCH_STATUSES),
            )
            .values(connection_revoked=True)
        )
        db_session.commit()

    def discard_open(self, db_session: DbSession, user_id: UUID, provider: str) -> None:
        """Close the batches that have not gone in, so a late run can't bring deleted data back. Failed ones too:
        their message may still be queued. Waits for an import that is already writing, so a delete that follows
        removes what it wrote."""
        self.lock(db_session, user_id, provider)
        db_session.execute(
            update(SdkBatch)
            .where(
                SdkBatch.user_id == user_id,
                SdkBatch.provider == provider,
                SdkBatch.status.notin_(CLOSED_BATCH_STATUSES),
            )
            .values(status=SdkBatchStatus.DISCARDED, updated_at=datetime.now(timezone.utc))
        )
        db_session.commit()

    def mark_ingested(self, db_session: DbSession, batch_id: UUID) -> None:
        # Whatever an earlier attempt recorded: the data is in now.
        db_session.execute(
            update(SdkBatch)
            .where(SdkBatch.id == batch_id, SdkBatch.status != SdkBatchStatus.DISCARDED)
            .values(status=SdkBatchStatus.INGESTED, error=None, updated_at=datetime.now(timezone.utc))
        )
        db_session.commit()

    def mark_failed(self, db_session: DbSession, batch_id: UUID, error: str) -> None:
        # A duplicate delivery failing after the batch went in or was discarded must not undo that.
        db_session.execute(
            update(SdkBatch)
            .where(SdkBatch.id == batch_id, SdkBatch.status.notin_(CLOSED_BATCH_STATUSES))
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

    def claim_stale(self, db_session: DbSession, cutoff: datetime, limit: int, max_requeues: int) -> StaleBatches:
        """Requeueable batches nobody touched since the cutoff, claimed for one more delivery.

        A batch already requeued max_requeues times is marked failed and returned as given up instead.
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
        stale = StaleBatches([], [])
        for row in rows:
            batch = ClaimedBatch(
                row.id, row.user_id, row.provider, row.payload_ref or "", row.sync_session_id, row.sync_type
            )
            row.updated_at = now
            if row.requeues >= max_requeues:
                row.status = SdkBatchStatus.FAILED
                row.error = f"Not ingested after {row.requeues} requeues; last error: {row.error or 'none'}"
                stale.given_up.append(batch)
            else:
                row.requeues += 1
                stale.claimed.append(batch)
        db_session.commit()
        return stale

    def purge(
        self,
        db_session: DbSession,
        statuses: Collection[SdkBatchStatus],
        cutoff: datetime,
        limit: int,
        *,
        keep_written: bool = False,
    ) -> int:
        """Delete up to limit batches in one of statuses last touched before the cutoff; with keep_written, not
        those whose writes an older batch may still have to work around."""
        stale_ids = (
            select(SdkBatch.id)
            .where(
                SdkBatch.status.in_(statuses),
                SdkBatch.updated_at < cutoff,
                *([SdkBatch.written.is_(None)] if keep_written else []),
            )
            .limit(limit)
            .scalar_subquery()
        )
        result = db_session.execute(delete(SdkBatch).where(SdkBatch.id.in_(stale_ids)))
        db_session.commit()
        return result.rowcount or 0  # ty: ignore[missing-attribute]


sdk_batch_repository = SdkBatchRepository()
