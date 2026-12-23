from app.services.providers.apple.coverage import (
    HEALTH_EVENT_TYPES,
    HEALTH_SCORES,
    MEAL_FIELDS,
    REPRODUCTIVE_HEALTH_TYPES,
    SLEEP_FIELDS,
    SYMPTOM_TYPES,
    TIMESERIES,
    WORKOUT_FIELDS,
)
from app.services.providers.base_strategy import BaseProviderStrategy, ProviderCapabilities, ProviderCoverage


class AppleStrategy(BaseProviderStrategy):
    """Apple Health provider implementation.

    Metadata only: ingestion runs through the shared SDK pipeline
    (``app/services/sdk/``) and the XML import under ``apple_xml/``.
    """

    @property
    def name(self) -> str:
        return "apple"

    @property
    def display_name(self) -> str:
        return "Apple Health"

    @property
    def api_base_url(self) -> str:
        return ""  # Apple Health doesn't have a cloud API

    @property
    def capabilities(self) -> ProviderCapabilities:
        # Apple Health data arrives exclusively via XML export or HealthKit SDK.
        # No cloud OAuth, no REST polling, no server-side webhooks.
        return ProviderCapabilities(client_sdk=True, file_import=True)

    @property
    def coverage(self) -> ProviderCoverage:
        return ProviderCoverage(
            timeseries=TIMESERIES,
            workout_fields=WORKOUT_FIELDS,
            sleep_fields=SLEEP_FIELDS,
            meal_fields=MEAL_FIELDS,
            reproductive_health_types=REPRODUCTIVE_HEALTH_TYPES,
            symptom_types=SYMPTOM_TYPES,
            health_event_types=HEALTH_EVENT_TYPES,
            health_scores=HEALTH_SCORES,
        )
