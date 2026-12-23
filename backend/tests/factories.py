"""
Factory-boy factories for creating test data.

Usage:
    from tests.factories import UserFactory, DeveloperFactory
    user = UserFactory()  # Database initialized automatically on first use
    developer = DeveloperFactory(email="custom@example.com")
"""

from collections.abc import Callable
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import uuid4

import factory
from factory import LazyAttribute, LazyFunction, Sequence
from sqlalchemy.orm import Session

from app.constants.series_types.workout_detail_stats import WORKOUT_DETAIL_STATS
from app.models import (
    ApiKey,
    Application,
    DataSource,
    Developer,
    EventRecord,
    EventRecordDetail,
    HealthEventDetails,
    HealthScore,
    MealDetails,
    PersonalRecord,
    ProviderSetting,
    ReproductiveHealthDetails,
    SeriesAggregate,
    SeriesSample,
    SeriesTypeDefinition,
    SleepDetails,
    SymptomDetails,
    User,
    UserConnection,
    WorkoutDetails,
)
from app.repositories.aggregate_repository import AggregateRepository
from app.repositories.event_record_detail_repository import EventRecordDetailRepository
from app.repositories.series_rollup_repository import SeriesRollupRepository
from app.schemas.auth import ConnectionStatus
from app.schemas.enums import (
    ComputedBy,
    EventCategory,
    HealthScoreCategory,
    PeriodKind,
    ProviderName,
    SeriesType,
    get_series_type_id,
)
from app.schemas.model_crud.activities import CalendarPeriod, EventRecordDetailCreate
from app.utils.security import get_password_hash, hash_api_key

session_provider: ContextVar[Callable[[], Session]] = ContextVar("factory_session_provider")


def get_factory_session() -> Session:
    """Resolve the current test's database only when a factory needs to persist data."""
    return session_provider.get()()


class BaseFactory(factory.alchemy.SQLAlchemyModelFactory):
    """Base factory for all SQLAlchemy models."""

    class Meta:
        abstract = True
        sqlalchemy_session_factory = get_factory_session
        sqlalchemy_session_persistence = "flush"  # Don't commit, let test handle rollback

    @classmethod
    def reset_session(cls) -> None:
        """Forget cached sessions on this factory and its subclasses; db handles closing them."""
        cls._meta.sqlalchemy_session = None
        for subclass in cls.__subclasses__():
            subclass.reset_session()


class SeriesTypeDefinitionFactory(BaseFactory):
    """Factory for SeriesTypeDefinition model.

    Note: heart_rate and other standard series types are seeded at session scope.
    Use get_or_create_heart_rate() for tests that need the heart_rate type.
    """

    class Meta:
        model = SeriesTypeDefinition

    code = factory.Sequence(lambda n: f"test_series_type_{n}")
    unit = "test_unit"

    @classmethod
    def _seeded(cls, id: int, code: str, unit: str) -> SeriesTypeDefinition:
        """Return the series type seeded at session scope, creating it if seeding was skipped."""
        existing = get_factory_session().get(SeriesTypeDefinition, id)
        return existing or cls(id=id, code=code, unit=unit)

    @classmethod
    def get_or_create_heart_rate(cls) -> SeriesTypeDefinition:
        return cls._seeded(1, "heart_rate", "bpm")

    @classmethod
    def get_or_create_steps(cls) -> SeriesTypeDefinition:
        return cls._seeded(80, "steps", "count")

    @classmethod
    def get_or_create_energy(cls) -> SeriesTypeDefinition:
        return cls._seeded(81, "energy", "kcal")

    @classmethod
    def get_or_create_basal_energy(cls) -> SeriesTypeDefinition:
        return cls._seeded(82, "basal_energy", "kcal")

    @classmethod
    def get_or_create_total_energy(cls) -> SeriesTypeDefinition:
        return cls._seeded(89, "total_energy", "kcal")

    @classmethod
    def get_or_create_distance(cls) -> SeriesTypeDefinition:
        return cls._seeded(185, "distance", "meters")

    @classmethod
    def get_or_create_distance_walking_running(cls) -> SeriesTypeDefinition:
        return cls._seeded(100, "distance_walking_running", "meters")

    @classmethod
    def get_or_create_flights_climbed(cls) -> SeriesTypeDefinition:
        return cls._seeded(86, "flights_climbed", "count")

    @classmethod
    def get_or_create_active_time(cls) -> SeriesTypeDefinition:
        return cls._seeded(88, "active_time", "minutes")

    @classmethod
    def get_or_create_weight(cls) -> SeriesTypeDefinition:
        return cls._seeded(41, "weight", "kg")

    @classmethod
    def get_or_create_height(cls) -> SeriesTypeDefinition:
        return cls._seeded(40, "height", "cm")

    @classmethod
    def get_or_create_body_fat_percentage(cls) -> SeriesTypeDefinition:
        return cls._seeded(42, "body_fat_percentage", "percent")

    @classmethod
    def get_or_create_lean_body_mass(cls) -> SeriesTypeDefinition:
        return cls._seeded(44, "lean_body_mass", "kg")

    @classmethod
    def get_or_create_resting_heart_rate(cls) -> SeriesTypeDefinition:
        return cls._seeded(2, "resting_heart_rate", "bpm")

    @classmethod
    def get_or_create_heart_rate_variability_sdnn(cls) -> SeriesTypeDefinition:
        return cls._seeded(3, "heart_rate_variability_sdnn", "ms")

    @classmethod
    def get_or_create_heart_rate_variability_rmssd(cls) -> SeriesTypeDefinition:
        return cls._seeded(7, "heart_rate_variability_rmssd", "ms")

    @classmethod
    def get_or_create_blood_pressure_systolic(cls) -> SeriesTypeDefinition:
        return cls._seeded(22, "blood_pressure_systolic", "mmHg")

    @classmethod
    def get_or_create_blood_pressure_diastolic(cls) -> SeriesTypeDefinition:
        return cls._seeded(23, "blood_pressure_diastolic", "mmHg")

    @classmethod
    def get_or_create_body_temperature(cls) -> SeriesTypeDefinition:
        return cls._seeded(45, "body_temperature", "celsius")


class UserFactory(BaseFactory):
    """Factory for User model."""

    class Meta:
        model = User

    id = LazyFunction(uuid4)
    created_at = LazyFunction(lambda: datetime.now(timezone.utc))
    email = factory.Faker("email")
    first_name = factory.Faker("first_name")
    last_name = factory.Faker("last_name")
    external_user_id = None
    is_seed = False


class PersonalRecordFactory(BaseFactory):
    """Factory for PersonalRecord model."""

    class Meta:
        model = PersonalRecord

    id = LazyFunction(uuid4)
    user = factory.SubFactory(UserFactory)
    birth_date = None
    sex = None
    gender = None


class DeveloperFactory(BaseFactory):
    """Factory for Developer model."""

    class Meta:
        model = Developer

    id = LazyFunction(uuid4)
    created_at = LazyFunction(lambda: datetime.now(timezone.utc))
    updated_at = LazyFunction(lambda: datetime.now(timezone.utc))
    email = factory.Faker("email")
    hashed_password = LazyAttribute(lambda o: get_password_hash(o.password))

    class Params:
        password = "test_password"


class ApiKeyFactory(BaseFactory):
    """Factory for ApiKey model.

    Only the hash of the key is persisted, so the raw value is exposed on the created
    instance as ``plain_key`` for tests that need to authenticate with it.
    """

    class Meta:
        model = ApiKey

    id = LazyFunction(uuid4)
    name = Sequence(lambda n: f"Test API Key {n}")
    created_at = LazyFunction(lambda: datetime.now(timezone.utc))

    @classmethod
    def _create(cls, model_class: type[ApiKey], *args: Any, **kwargs: Any) -> ApiKey:
        """Override create to handle developer relationship and key hashing."""
        developer = kwargs.pop("developer", None)
        # Remove any stale created_by that might have been set
        kwargs.pop("created_by", None)
        if developer is None:
            # Create a developer if not provided
            developer = DeveloperFactory()
        kwargs["created_by"] = developer.id

        plain_key = kwargs.pop("plain_key", None) or f"sk-{uuid4().hex[:32]}"
        kwargs.setdefault("key_hash", hash_api_key(plain_key))
        kwargs.setdefault("key_prefix", plain_key[:10])
        api_key = super()._create(model_class, *args, **kwargs)
        api_key.plain_key = plain_key  # type: ignore[attr-defined]
        return api_key


class ApplicationFactory(BaseFactory):
    """Factory for Application model (SDK apps)."""

    class Meta:
        model = Application

    id = LazyFunction(uuid4)
    app_id = LazyFunction(lambda: f"app_{uuid4().hex[:32]}")
    name = Sequence(lambda n: f"Test Application {n}")
    created_at = LazyFunction(lambda: datetime.now(timezone.utc))
    updated_at = LazyFunction(lambda: datetime.now(timezone.utc))

    @classmethod
    def _create(cls, model_class: type[Application], *args: Any, **kwargs: Any) -> Application:
        """Override create to handle developer relationship and password hashing."""
        developer = kwargs.pop("developer", None)
        # Remove any stale developer_id that might have been set
        kwargs.pop("developer_id", None)
        if developer is None:
            # Create a developer if not provided
            developer = DeveloperFactory()
        kwargs["developer_id"] = developer.id

        # Handle app_secret -> app_secret_hash conversion with real bcrypt
        # Default to "test_app_secret" if not provided
        app_secret = kwargs.pop("app_secret", "test_app_secret")
        if "app_secret_hash" not in kwargs:
            kwargs["app_secret_hash"] = get_password_hash(app_secret)

        return super()._create(model_class, *args, **kwargs)


class DataSourceFactory(BaseFactory):
    """Factory for DataSource model."""

    class Meta:
        model = DataSource

    id = LazyFunction(uuid4)
    provider = ProviderName.APPLE
    device_model = LazyFunction(lambda: f"TestDevice-{uuid4().hex[:8]}")
    software_version = "1.0.0"
    source = "apple_health_sdk"
    device_type = "watch"

    @classmethod
    def _create(
        cls,
        model_class: type[DataSource],
        *args: Any,
        **kwargs: Any,
    ) -> DataSource:
        user = kwargs.pop("user", None)
        kwargs.pop("user_id", None)

        if user is None:
            user = UserFactory()
        kwargs["user_id"] = user.id

        # Handle provider parameter (ProviderName enum -> enum value)
        provider = kwargs.get("provider")
        if provider is not None and isinstance(provider, str):
            try:
                kwargs["provider"] = ProviderName(provider)
            except ValueError:
                kwargs["provider"] = ProviderName.UNKNOWN

        return super()._create(model_class, *args, **kwargs)


# Backward-compatible alias for tests still using the old name
DataSourceFactory = DataSourceFactory


class UserConnectionFactory(BaseFactory):
    """Factory for UserConnection model."""

    class Meta:
        model = UserConnection

    id = LazyFunction(uuid4)
    provider = "garmin"
    provider_user_id = LazyFunction(lambda: f"provider_{uuid4().hex[:8]}")
    provider_username = factory.Faker("user_name")
    access_token = LazyFunction(lambda: f"access_{uuid4().hex}")  # Optional for SDK providers
    refresh_token = LazyFunction(lambda: f"refresh_{uuid4().hex}")
    # Optional for SDK providers
    token_expires_at = LazyFunction(lambda: datetime.now(timezone.utc) + timedelta(days=1))
    scope = "read_all"
    status = ConnectionStatus.ACTIVE
    last_synced_at = None
    created_at = LazyFunction(lambda: datetime.now(timezone.utc))
    updated_at = LazyFunction(lambda: datetime.now(timezone.utc))

    @classmethod
    def _create(cls, model_class: type[UserConnection], *args: Any, **kwargs: Any) -> UserConnection:
        """Override create to handle user relationship."""
        user = kwargs.pop("user", None)
        # Remove any stale user_id that might have been set
        kwargs.pop("user_id", None)
        # Handle common field name mistakes
        if "provider_name" in kwargs:
            kwargs["provider"] = kwargs.pop("provider_name")
        if user is None:
            user = UserFactory()
        kwargs["user_id"] = user.id
        return super()._create(model_class, *args, **kwargs)


class EventRecordFactory(BaseFactory):
    """Factory for EventRecord model."""

    class Meta:
        model = EventRecord

    id = LazyFunction(uuid4)
    category = "workout"
    type = "running"
    source_name = "Apple Watch"
    duration_seconds = 3600
    start_datetime = LazyFunction(lambda: datetime.now(timezone.utc))
    end_datetime = LazyAttribute(
        lambda o: datetime.fromtimestamp(o.start_datetime.timestamp() + (o.duration_seconds or 3600), tz=timezone.utc),
    )

    @classmethod
    def _create(cls, model_class: type[EventRecord], *args: Any, **kwargs: Any) -> EventRecord:
        """Override create to handle data_source relationship and type_ alias."""
        # Support both "mapping" (legacy) and "data_source" parameter names
        data_source = kwargs.pop("data_source", None) or kwargs.pop("mapping", None)
        # Remove any stale data_source_id that might have been set
        kwargs.pop("data_source_id", None)
        if data_source is None:
            data_source = DataSourceFactory()
        kwargs["data_source_id"] = data_source.id

        # Handle type_ alias
        if "type_" in kwargs:
            kwargs["type"] = kwargs.pop("type_")

        return super()._create(model_class, *args, **kwargs)


class DataPointSeriesFactory(BaseFactory):
    """Factory for SeriesSample model."""

    class Meta:
        model = SeriesSample

    value = LazyFunction(lambda: Decimal("72.0"))
    recorded_at = LazyFunction(lambda: datetime.now(timezone.utc))

    @classmethod
    def _create(cls, model_class: type[SeriesSample], *args: Any, **kwargs: Any) -> SeriesSample:
        """Override create to handle relationships."""
        # Support both "mapping" (legacy) and "data_source" parameter names
        data_source = kwargs.pop("data_source", None) or kwargs.pop("mapping", None)
        series_type = kwargs.pop("series_type", None)

        if data_source is None:
            data_source = DataSourceFactory()
        if series_type is None:
            # Use the pre-seeded heart_rate series type
            series_type = SeriesTypeDefinitionFactory.get_or_create_heart_rate()

        kwargs["data_source_id"] = data_source.id
        kwargs["series_type_definition_id"] = series_type.id

        # Convert value to Decimal if needed
        if "value" in kwargs and not isinstance(kwargs["value"], Decimal):
            kwargs["value"] = Decimal(str(kwargs["value"]))

        return super()._create(model_class, *args, **kwargs)


class HealthScoreFactory(BaseFactory):
    """Factory for HealthScore model."""

    class Meta:
        model = HealthScore

    id = LazyFunction(uuid4)
    category = HealthScoreCategory.SLEEP
    value = LazyFunction(lambda: Decimal("75.00"))
    qualifier = "GOOD"
    recorded_at = LazyFunction(lambda: datetime.now(timezone.utc))
    zone_offset = None
    provider = ProviderName.GARMIN
    components = None

    @classmethod
    def _create(cls, model_class: type[HealthScore], *args: Any, **kwargs: Any) -> HealthScore:
        if "data_source_id" in kwargs:
            kwargs.pop("data_source", None)
        else:
            data_source = kwargs.pop("data_source", None)
            if data_source is None:
                data_source = DataSourceFactory()
            kwargs["data_source_id"] = data_source.id
            if "user_id" not in kwargs:
                kwargs["user_id"] = data_source.user_id
        return super()._create(model_class, *args, **kwargs)


class ProviderSettingFactory(BaseFactory):
    """Factory for ProviderSetting model."""

    class Meta:
        model = ProviderSetting

    provider = "garmin"
    is_enabled = True
    live_sync_mode = None


class WorkoutDetailsFactory(BaseFactory):
    """Factory for WorkoutDetails model."""

    class Meta:
        model = WorkoutDetails

    heart_rate_avg = LazyFunction(lambda: Decimal("145.5"))
    heart_rate_max = 175
    heart_rate_min = 95
    steps_count = 8500

    @classmethod
    def _create(cls, model_class: type[WorkoutDetails], *args: Any, **kwargs: Any) -> WorkoutDetails:
        """Override create to handle event_record relationship."""
        event_record = kwargs.pop("event_record", None)
        # Remove any stale record_id that might have been set
        kwargs.pop("record_id", None)
        if event_record is None:
            event_record = EventRecordFactory(category="workout")
        kwargs["record_id"] = event_record.id

        # Convert heart_rate_avg to Decimal if needed
        if "heart_rate_avg" in kwargs and not isinstance(kwargs["heart_rate_avg"], Decimal):
            kwargs["heart_rate_avg"] = Decimal(str(kwargs["heart_rate_avg"]))

        detail = super()._create(model_class, *args, **kwargs)
        # As the detail save path does: the statistics also land in event_record_aggregate.
        creator = EventRecordDetailCreate(
            record_id=detail.record_id, **{column: getattr(detail, column) for column in WORKOUT_DETAIL_STATS}
        )
        session = get_factory_session()
        EventRecordDetailRepository(EventRecordDetail)._mirror_workout_stats(session, [creator], EventCategory.WORKOUT)
        return detail


class SleepDetailsFactory(BaseFactory):
    """Factory for SleepDetails model."""

    class Meta:
        model = SleepDetails

    sleep_total_duration_minutes = 480  # 8 hours
    sleep_deep_minutes = 120  # 2 hours
    sleep_light_minutes = 240  # 4 hours
    sleep_rem_minutes = 90  # 1.5 hours
    sleep_awake_minutes = 30  # 30 min

    @classmethod
    def _create(cls, model_class: type[SleepDetails], *args: Any, **kwargs: Any) -> SleepDetails:
        """Override create to handle event_record relationship."""
        event_record = kwargs.pop("event_record", None)
        # Remove any stale record_id that might have been set
        kwargs.pop("record_id", None)
        if event_record is None:
            event_record = EventRecordFactory(category="sleep", type="sleep")
        kwargs["record_id"] = event_record.id
        return super()._create(model_class, *args, **kwargs)


class ReproductiveHealthDetailsFactory(BaseFactory):
    """Factory for ReproductiveHealthDetails model."""

    class Meta:
        model = ReproductiveHealthDetails

    value = "medium"

    @classmethod
    def _create(
        cls, model_class: type[ReproductiveHealthDetails], *args: Any, **kwargs: Any
    ) -> ReproductiveHealthDetails:
        """Override create to handle event_record relationship."""
        event_record = kwargs.pop("event_record", None)
        kwargs.pop("record_id", None)
        if event_record is None:
            event_record = EventRecordFactory(category="reproductive_health", type_="menstrual_flow")
        kwargs["record_id"] = event_record.id
        return super()._create(model_class, *args, **kwargs)


class SymptomDetailsFactory(BaseFactory):
    """Factory for SymptomDetails model."""

    class Meta:
        model = SymptomDetails

    @classmethod
    def _create(cls, model_class: type[SymptomDetails], *args: Any, **kwargs: Any) -> SymptomDetails:
        """Override create to handle event_record relationship."""
        event_record = kwargs.pop("event_record", None)
        kwargs.pop("record_id", None)
        if event_record is None:
            event_record = EventRecordFactory(category="symptom", type_="headache")
        kwargs["record_id"] = event_record.id
        return super()._create(model_class, *args, **kwargs)


class HealthEventDetailsFactory(BaseFactory):
    """Factory for HealthEventDetails model."""

    class Meta:
        model = HealthEventDetails

    @classmethod
    def _create(cls, model_class: type[HealthEventDetails], *args: Any, **kwargs: Any) -> HealthEventDetails:
        """Override create to handle event_record relationship."""
        event_record = kwargs.pop("event_record", None)
        kwargs.pop("record_id", None)
        if event_record is None:
            event_record = EventRecordFactory(category="health_event", type_="mindful_session")
        kwargs["record_id"] = event_record.id
        return super()._create(model_class, *args, **kwargs)


class MealDetailsFactory(BaseFactory):
    """Factory for MealDetails model."""

    class Meta:
        model = MealDetails

    title = "Grilled Chicken Breast"
    meal_type = "lunch"
    nutrients = LazyFunction(dict)

    @classmethod
    def _create(cls, model_class: type[MealDetails], *args: Any, **kwargs: Any) -> MealDetails:
        """Override create to handle event_record relationship."""
        event_record = kwargs.pop("event_record", None)
        # Remove any stale record_id that might have been set
        kwargs.pop("record_id", None)
        if event_record is None:
            event_record = EventRecordFactory(category="meal")
        kwargs["record_id"] = event_record.id
        return super()._create(model_class, *args, **kwargs)


__all__ = [
    "BaseFactory",
    "SeriesTypeDefinitionFactory",
    "UserFactory",
    "DeveloperFactory",
    "ApiKeyFactory",
    "ApplicationFactory",
    "DataSourceFactory",
    "DataSourceFactory",  # Backward-compatible alias for DataSourceFactory
    "UserConnectionFactory",
    "EventRecordFactory",
    "DataPointSeriesFactory",
    "ProviderSettingFactory",
    "WorkoutDetailsFactory",
    "SleepDetailsFactory",
    "MealDetailsFactory",
]


def roll_up_everything(db: Session) -> None:
    """What the rollup job does once it has run: day and session aggregates out of every source's samples."""
    repo = SeriesRollupRepository()
    for source in db.query(DataSource):
        repo.roll_up(db, source.id, repo.days_before(db, source.id, date(9000, 1, 1)))
    db.flush()


def provider_day(db: Session, source: DataSource, series_type: SeriesType, day: date, **stats: Decimal | int) -> None:
    """A day value as a provider sends it: one series_aggregate row computed by the provider."""
    period = CalendarPeriod.of_date(day)
    AggregateRepository(SeriesAggregate).upsert(
        db,
        [
            {
                "data_source_id": source.id,
                "series_type_definition_id": get_series_type_id(series_type),
                "period_kind": PeriodKind.DAY,
                "period_start": period.start,
                "period_end": period.end,
                "zone_offset": period.zone_offset,
                "computed_by": ComputedBy.PROVIDER,
                "count": 1,
                **stats,
            }
        ],
    )
