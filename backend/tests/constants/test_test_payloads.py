import pytest

from app.constants.webhooks.test_payloads import EXAMPLE_PAYLOADS, get_test_payload
from app.schemas.webhooks.event_types import EVENT_TYPE_DESCRIPTIONS, WebhookEventType


def test_a_core_event_type_gets_its_example_payload() -> None:
    event_type, example = next(iter(EXAMPLE_PAYLOADS.items()))

    assert get_test_payload(event_type) == example


@pytest.mark.parametrize("event_type", [WebhookEventType.SYMPTOM_CREATED, WebhookEventType.HEALTH_EVENT_CREATED])
def test_symptoms_and_health_events_have_an_example_payload(event_type: WebhookEventType) -> None:
    payload = get_test_payload(event_type)

    assert payload["type"] == event_type
    assert payload["data"]["value" if event_type == WebhookEventType.SYMPTOM_CREATED else "threshold"] is not None
    assert event_type in EVENT_TYPE_DESCRIPTIONS


def test_an_event_type_without_an_example_gets_a_minimal_payload() -> None:
    assert get_test_payload("my_extension.thing.created") == {"type": "my_extension.thing.created", "data": {}}
