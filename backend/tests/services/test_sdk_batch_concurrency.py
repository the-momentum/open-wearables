"""Batches of one user that are imported at the same time, from separate sessions.

The regular `db` fixture keeps a test on one connection, so it cannot show a race.
"""

import threading
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest
from pytest_mock import MockerFixture
from sqlalchemy import delete

from app.models import DataSource, InstanceSettings, ProviderPriority, SdkBatch, SeriesSample, User
from app.repositories.sdk_batch_repository import sdk_batch_repository
from app.schemas.enums import SdkBatchStatus
from app.services.sdk.import_service import SdkBatchClosedError, import_service

_AT = datetime(2026, 12, 15, 8, tzinfo=timezone.utc)


@pytest.fixture
def user_id(session_factory: Any) -> Generator[UUID, None, None]:
    """Commit a user for real, and remove everything the test committed afterwards."""
    user_id = uuid4()
    with session_factory() as session:
        session.add(User(id=user_id, created_at=datetime.now(timezone.utc), email=f"{user_id}@example.com"))
        session.commit()
    yield user_id
    with session_factory() as session:
        session.execute(delete(User).where(User.id == user_id))
        # An import creates these two when missing, and other tests expect none
        session.execute(delete(ProviderPriority))
        session.execute(delete(InstanceSettings))
        session.commit()


def _add_batch(session_factory: Any, user_id: UUID, age: timedelta) -> UUID:
    batch_id = uuid4()
    now = datetime.now(timezone.utc)
    with session_factory() as session:
        session.add(
            SdkBatch(
                id=batch_id,
                user_id=user_id,
                provider="apple",
                status=SdkBatchStatus.RECEIVED,
                created_at=now - age,
                updated_at=now,
            )
        )
        session.commit()
    return batch_id


def _import(session_factory: Any, user_id: UUID, batch_id: UUID, value: float) -> None:
    record = {
        "id": str(uuid4()),
        "type": "HKQuantityTypeIdentifierHeartRate",
        "startDate": _AT.isoformat(),
        "endDate": _AT.isoformat(),
        "zoneOffset": "+00:00",
        "source": {"appId": "com.apple.health", "deviceModel": "Watch7,1", "deviceType": "watch"},
        "value": value,
        "unit": "count/min",
    }
    payload = {
        "provider": "apple",
        "sdkVersion": "1.0.0",
        "syncTimestamp": _AT.isoformat(),
        "data": {"records": [record]},
    }
    with session_factory() as session:
        import_service.load_data(session, payload, str(user_id), batch_id=str(batch_id))


def _stored(session_factory: Any, user_id: UUID) -> list[float]:
    with session_factory() as session:
        rows = (
            session.query(SeriesSample.value)
            .join(DataSource, SeriesSample.data_source_id == DataSource.id)
            .filter(DataSource.user_id == user_id)
        )
        return [float(value) for (value,) in rows]


def test_a_newer_batch_wins_against_an_older_one_running_at_the_same_time(
    mocker: MockerFixture, session_factory: Any, user_id: UUID
) -> None:
    older = _add_batch(session_factory, user_id, timedelta(minutes=2))
    newer = _add_batch(session_factory, user_id, timedelta(minutes=1))
    newer_import = threading.Thread(target=_import, args=(session_factory, user_id, newer, 65))
    written_since = sdk_batch_repository.written_since

    def newer_starts_after_the_read(session: Any, batch_id: UUID) -> list[dict[str, Any]]:
        writes = written_since(session, batch_id)
        if batch_id == older:
            newer_import.start()
            # Without the lock it is through by now, and the older batch overwrites it
            newer_import.join(timeout=1)
        return writes

    mocker.patch.object(sdk_batch_repository, "written_since", side_effect=newer_starts_after_the_read)

    _import(session_factory, user_id, older, 60)
    newer_import.join(timeout=5)

    assert not newer_import.is_alive()
    assert _stored(session_factory, user_id) == [65]


def test_a_batch_waiting_for_a_purge_does_not_go_in(session_factory: Any, user_id: UUID) -> None:
    batch = _add_batch(session_factory, user_id, timedelta(minutes=1))
    outcome: list[BaseException] = []

    def run() -> None:
        try:
            _import(session_factory, user_id, batch, 60)
        except SdkBatchClosedError as e:
            outcome.append(e)

    waiting_import = threading.Thread(target=run)
    with session_factory() as session:
        sdk_batch_repository.lock(session, user_id, "apple")
        waiting_import.start()
        waiting_import.join(timeout=0.5)
        assert waiting_import.is_alive()
        sdk_batch_repository.discard_open(session, user_id, "apple")
    waiting_import.join(timeout=5)

    assert len(outcome) == 1
    assert _stored(session_factory, user_id) == []
