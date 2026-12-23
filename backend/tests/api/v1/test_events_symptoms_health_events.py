"""GET and DELETE /api/v1/users/{user_id}/events/symptoms and /events/health-events."""

from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import EventRecord, HealthEventDetails, SymptomDetails
from tests.factories import (
    ApiKeyFactory,
    DataSourceFactory,
    EventRecordFactory,
    HealthEventDetailsFactory,
    SymptomDetailsFactory,
    UserFactory,
)
from tests.utils import api_key_headers

DAY = datetime(2026, 11, 1, tzinfo=timezone.utc)
RANGE = {"start_date": "2026-10-01T00:00:00Z", "end_date": "2026-12-01T00:00:00Z"}


class Endpoint(NamedTuple):
    path: str
    category: str
    # Two types it lists, and one of the other endpoint
    types: tuple[str, str]
    foreign_type: str


SYMPTOMS = Endpoint("symptoms", "symptom", ("headache", "mood_changes"), "mindful_session")
HEALTH_EVENTS = Endpoint("health-events", "health_event", ("mindful_session", "stand_hour"), "headache")

pytestmark = pytest.mark.parametrize("endpoint", [SYMPTOMS, HEALTH_EVENTS], ids=lambda endpoint: endpoint.path)


def _entry(
    endpoint: Endpoint, data_source: object, entry_type: str, start: datetime = DAY, end: datetime | None = None
) -> EventRecord:
    record = EventRecordFactory(
        mapping=data_source,
        category=endpoint.category,
        type_=entry_type,
        start_datetime=start,
        end_datetime=end or start + timedelta(hours=1),
        duration_seconds=None,
    )
    if endpoint is SYMPTOMS:
        SymptomDetailsFactory(event_record=record, value="not_present")
    else:
        HealthEventDetailsFactory(
            event_record=record, value=None, threshold=120, threshold_unit="count/min", audio_level_db=90.5
        )
    return record


def _list(client: TestClient, endpoint: Endpoint, user_id: UUID, **params: Any) -> dict[str, Any]:
    response = client.get(
        f"/api/v1/users/{user_id}/events/{endpoint.path}",
        params={**RANGE, **params},
        headers=api_key_headers(ApiKeyFactory().plain_key),
    )
    assert response.status_code == 200, response.text
    return response.json()


class TestList:
    def test_lists_entries_with_their_details(self, client: TestClient, db: Session, endpoint: Endpoint) -> None:
        user = UserFactory()
        record = _entry(endpoint, DataSourceFactory(user=user, provider="apple"), endpoint.types[0])

        body = _list(client, endpoint, user.id)

        assert body["pagination"]["total_count"] == 1
        entry = body["data"][0]
        assert entry["id"] == str(record.id)
        assert entry["type"] == endpoint.types[0]
        assert entry["start_time"] == "2026-11-01T00:00:00Z"
        assert entry["end_time"] == "2026-11-01T01:00:00Z"
        assert entry["source"]["provider"] == "apple"
        if endpoint is SYMPTOMS:
            assert entry["value"] == "not_present"
        else:
            assert (entry["value"], entry["threshold"], entry["threshold_unit"]) == (None, 120.0, "count/min")
            assert entry["audio_level_db"] == 90.5

    def test_no_entries_is_an_empty_page(self, client: TestClient, db: Session, endpoint: Endpoint) -> None:
        user = UserFactory()
        EventRecordFactory(mapping=DataSourceFactory(user=user), category="workout", start_datetime=DAY)

        body = _list(client, endpoint, user.id)

        assert body["data"] == []
        assert body["pagination"]["total_count"] == 0
        assert body["pagination"]["has_more"] is False

    def test_another_users_entries_are_not_listed(self, client: TestClient, db: Session, endpoint: Endpoint) -> None:
        source = DataSourceFactory(user=UserFactory())
        _entry(endpoint, source, endpoint.types[0])
        user = UserFactory()

        assert _list(client, endpoint, user.id)["data"] == []
        assert _list(client, endpoint, user.id, data_source_id=str(source.id))["data"] == []

    def test_filters_by_type(self, client: TestClient, db: Session, endpoint: Endpoint) -> None:
        user = UserFactory()
        source = DataSourceFactory(user=user)
        for entry_type in endpoint.types:
            _entry(endpoint, source, entry_type)

        body = _list(client, endpoint, user.id, type=endpoint.types[1])

        assert [entry["type"] for entry in body["data"]] == [endpoint.types[1]]
        assert body["pagination"]["total_count"] == 1

    def test_unknown_type_is_rejected(self, client: TestClient, db: Session, endpoint: Endpoint) -> None:
        user = UserFactory()

        for entry_type in ("telepathy", endpoint.foreign_type):
            response = client.get(
                f"/api/v1/users/{user.id}/events/{endpoint.path}",
                params={**RANGE, "type": entry_type},
                headers=api_key_headers(ApiKeyFactory().plain_key),
            )
            assert response.status_code == 422

    def test_filters_by_source(self, client: TestClient, db: Session, endpoint: Endpoint) -> None:
        user = UserFactory()
        phone = DataSourceFactory(user=user, provider="apple", source="com.apple.Health", device_model="iPhone15,2")
        other = DataSourceFactory(user=user, provider="health_connect", source="other.app", device_model="Pixel 9")
        kept = _entry(endpoint, phone, endpoint.types[0])
        _entry(endpoint, other, endpoint.types[0])

        for filters in (
            {"provider": "apple"},
            {"source": "com.apple.Health"},
            {"device_model": "iPhone15,2"},
            {"data_source_id": str(phone.id)},
        ):
            body = _list(client, endpoint, user.id, **filters)
            assert [entry["id"] for entry in body["data"]] == [str(kept.id)], filters

    def test_lists_entries_that_overlap_the_range(self, client: TestClient, db: Session, endpoint: Endpoint) -> None:
        user = UserFactory()
        source = DataSourceFactory(user=user)
        spanning = _entry(
            endpoint, source, endpoint.types[0], start=DAY - timedelta(days=1), end=DAY + timedelta(days=1)
        )
        _entry(endpoint, source, endpoint.types[1], start=DAY - timedelta(days=5))

        body = _list(client, endpoint, user.id, start_date=DAY.isoformat())

        assert [entry["id"] for entry in body["data"]] == [str(spanning.id)]

    def test_pages_through_entries(self, client: TestClient, db: Session, endpoint: Endpoint) -> None:
        user = UserFactory()
        source = DataSourceFactory(user=user)
        records = [_entry(endpoint, source, endpoint.types[0], start=DAY + timedelta(days=day)) for day in range(3)]

        first = _list(client, endpoint, user.id, limit=2)
        second = _list(client, endpoint, user.id, limit=2, cursor=first["pagination"]["next_cursor"])

        assert first["pagination"]["has_more"] is True
        assert [e["id"] for e in first["data"] + second["data"]] == [str(r.id) for r in reversed(records)]

    def test_needs_an_api_key(self, client: TestClient, db: Session, endpoint: Endpoint) -> None:
        url = f"/api/v1/users/{UserFactory().id}/events/{endpoint.path}"

        assert client.get(url, params=RANGE).status_code == 401
        assert client.delete(f"{url}/{uuid4()}").status_code == 401


class TestDelete:
    def _delete(self, client: TestClient, endpoint: Endpoint, user_id: UUID, record_id: UUID) -> int:
        return client.delete(
            f"/api/v1/users/{user_id}/events/{endpoint.path}/{record_id}",
            headers=api_key_headers(ApiKeyFactory().plain_key),
        ).status_code

    def test_delete_cascades_details(self, client: TestClient, db: Session, endpoint: Endpoint) -> None:
        user = UserFactory()
        record = _entry(endpoint, DataSourceFactory(user=user), endpoint.types[0])
        details = SymptomDetails if endpoint is SYMPTOMS else HealthEventDetails
        assert db.get(details, record.id) is not None

        assert self._delete(client, endpoint, user.id, record.id) == 204
        assert db.get(EventRecord, record.id) is None
        assert db.get(details, record.id) is None

    def test_another_users_entry_is_not_found(self, client: TestClient, db: Session, endpoint: Endpoint) -> None:
        record = _entry(endpoint, DataSourceFactory(user=UserFactory()), endpoint.types[0])

        assert self._delete(client, endpoint, UserFactory().id, record.id) == 404
        assert db.get(EventRecord, record.id) is not None

    def test_an_entry_of_the_other_category_is_not_found(
        self, client: TestClient, db: Session, endpoint: Endpoint
    ) -> None:
        user = UserFactory()
        other = HEALTH_EVENTS if endpoint is SYMPTOMS else SYMPTOMS
        record = _entry(other, DataSourceFactory(user=user), other.types[0])

        assert self._delete(client, endpoint, user.id, record.id) == 404
        assert self._delete(client, endpoint, user.id, uuid4()) == 404
        assert db.get(EventRecord, record.id) is not None
