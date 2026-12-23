from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status

from app.database import DbSession
from app.schemas.enums import (
    EventCategory,
    HealthEventType,
    ProviderName,
    ReproductiveHealthType,
    SourceSelection,
    SymptomType,
    WorkoutType,
)
from app.schemas.model_crud.activities import EventRecordQueryParams, SleepInclude, WorkoutInclude
from app.schemas.responses.activity import (
    HealthEventRecord,
    Meal,
    MenstrualCycleRecord,
    ReproductiveHealthRecord,
    SleepSession,
    SleepTotals,
    SymptomRecord,
    Workout,
    WorkoutTotals,
)
from app.schemas.utils import PaginatedResponse
from app.services import ApiKeyDep
from app.services.event_record_service import event_record_service
from app.utils.dates import DateTimeQueryParam, parse_query_datetime, parse_query_end_datetime
from app.utils.pagination import DEFAULT_PAGE_SIZE, PageLimitQueryParam

router = APIRouter()

# Shared by each list and the totals that add it up, so the two cannot drift apart.
WorkoutTypeQuery = Annotated[
    WorkoutType | None,
    Query(alias="type", description="Exact normalized workout type. Unlike `record_type`, does not substring-match."),
]
IsNapQuery = Annotated[
    bool | None,
    Query(description="When true, return only naps; when false, only main sleep. Omit to return both."),
]
SessionSourceSelectionQuery = Annotated[
    Literal[SourceSelection.ALL, SourceSelection.PER_SESSION] | None,
    Query(
        description="`all` returns every source's sessions. `per_session` drops a session when the sessions of one "
        "source ranked higher by provider, then device type priority, cover at least `SESSION_DUPLICATE_OVERLAP` of "
        "it (default 0.5); sessions nothing better covers stay, and equally ranked sources never hide each other. "
        "Source filters narrow which sessions compete. Defaults to `all`."
    ),
]
FilterByPriorityQuery = Annotated[bool, Query(deprecated=True, description="Same as source_selection=per_session.")]


def _session_selection(source_selection: SourceSelection | None, filter_by_priority: bool) -> SourceSelection:
    if source_selection is not None:
        return source_selection
    return SourceSelection.PER_SESSION if filter_by_priority else SourceSelection.ALL


@router.get("/users/{user_id}/events/workouts")
def list_workouts(
    user_id: UUID,
    start_date: DateTimeQueryParam,
    end_date: DateTimeQueryParam,
    db: DbSession,
    _api_key: ApiKeyDep,
    include: Annotated[list[WorkoutInclude], Query(default_factory=list)],
    record_type: str | None = None,
    workout_type: WorkoutTypeQuery = None,
    cursor: str | None = None,
    limit: PageLimitQueryParam = DEFAULT_PAGE_SIZE,
    provider: ProviderName | None = None,
    source: str | None = None,
    device_model: str | None = None,
    data_source_id: UUID | None = None,
    source_selection: SessionSourceSelectionQuery = None,
) -> PaginatedResponse[Workout]:
    """Returns workout sessions."""
    params = EventRecordQueryParams(
        start_datetime=parse_query_datetime(start_date),
        end_datetime=parse_query_end_datetime(end_date),
        cursor=cursor,
        limit=limit,
        record_type=record_type,
        workout_type=workout_type,
        provider=provider,
        source=source,
        device_model=device_model,
        data_source_id=data_source_id,
    )
    return event_record_service.get_workouts(
        db, user_id, params, include=include, source_selection=source_selection or SourceSelection.ALL
    )


@router.get("/users/{user_id}/events/workouts/types")
def list_workout_types(
    user_id: UUID,
    db: DbSession,
    _api_key: ApiKeyDep,
) -> list[str]:
    """Returns the workout types this user actually has, for populating a filter."""
    return event_record_service.get_workout_types(db, user_id)


@router.get("/users/{user_id}/events/workouts/totals")
def get_workout_totals(
    user_id: UUID,
    start_date: DateTimeQueryParam,
    end_date: DateTimeQueryParam,
    db: DbSession,
    _api_key: ApiKeyDep,
    record_type: str | None = None,
    workout_type: WorkoutTypeQuery = None,
    provider: ProviderName | None = None,
    source: str | None = None,
    device_model: str | None = None,
    data_source_id: UUID | None = None,
    source_selection: SessionSourceSelectionQuery = None,
) -> WorkoutTotals:
    """Returns the count, duration, energy and distance of the workouts the same filters would list.

    Added up in the database, so it covers every matching workout however many
    there are, without paging through them.
    """
    params = EventRecordQueryParams(
        start_datetime=parse_query_datetime(start_date),
        end_datetime=parse_query_end_datetime(end_date),
        record_type=record_type,
        workout_type=workout_type,
        provider=provider,
        source=source,
        device_model=device_model,
        data_source_id=data_source_id,
    )
    return event_record_service.get_workout_totals(
        db, user_id, params, source_selection=source_selection or SourceSelection.ALL
    )


@router.get("/users/{user_id}/events/sleep")
def list_sleep_sessions(
    user_id: UUID,
    start_date: DateTimeQueryParam,
    end_date: DateTimeQueryParam,
    db: DbSession,
    _api_key: ApiKeyDep,
    include: Annotated[list[SleepInclude], Query(default_factory=list)],
    cursor: str | None = None,
    limit: PageLimitQueryParam = DEFAULT_PAGE_SIZE,
    provider: ProviderName | None = None,
    source: str | None = None,
    device_model: str | None = None,
    data_source_id: UUID | None = None,
    is_nap: IsNapQuery = None,
    source_selection: SessionSourceSelectionQuery = None,
    filter_by_priority: FilterByPriorityQuery = False,
) -> PaginatedResponse[SleepSession]:
    """Returns sleep sessions (including naps)."""
    params = EventRecordQueryParams(
        start_datetime=parse_query_datetime(start_date),
        end_datetime=parse_query_end_datetime(end_date),
        cursor=cursor,
        limit=limit,
        provider=provider,
        source=source,
        device_model=device_model,
        data_source_id=data_source_id,
        is_nap=is_nap,
    )
    return event_record_service.get_sleep_sessions(
        db, user_id, params, source_selection=_session_selection(source_selection, filter_by_priority), include=include
    )


@router.get("/users/{user_id}/events/sleep/totals")
def get_sleep_totals(
    user_id: UUID,
    start_date: DateTimeQueryParam,
    end_date: DateTimeQueryParam,
    db: DbSession,
    _api_key: ApiKeyDep,
    provider: ProviderName | None = None,
    source: str | None = None,
    device_model: str | None = None,
    data_source_id: UUID | None = None,
    is_nap: IsNapQuery = None,
    source_selection: SessionSourceSelectionQuery = None,
    filter_by_priority: FilterByPriorityQuery = False,
) -> SleepTotals:
    """Returns the count, naps, time asleep, time in bed and mean efficiency of the sessions.

    The same filters as the sleep list, so it adds up exactly what that would page through.

    Added up in the database, so it covers every matching session however many
    there are, without paging through them.
    """
    params = EventRecordQueryParams(
        start_datetime=parse_query_datetime(start_date),
        end_datetime=parse_query_end_datetime(end_date),
        provider=provider,
        source=source,
        device_model=device_model,
        data_source_id=data_source_id,
        is_nap=is_nap,
    )
    return event_record_service.get_sleep_totals(
        db, user_id, params, source_selection=_session_selection(source_selection, filter_by_priority)
    )


@router.get("/users/{user_id}/events/menstrual-cycles")
def list_menstrual_cycles(
    user_id: UUID,
    start_date: DateTimeQueryParam,
    end_date: DateTimeQueryParam,
    db: DbSession,
    _api_key: ApiKeyDep,
    cursor: str | None = None,
    limit: PageLimitQueryParam = DEFAULT_PAGE_SIZE,
    provider: ProviderName | None = None,
    source: str | None = None,
    device_model: str | None = None,
    data_source_id: UUID | None = None,
) -> PaginatedResponse[MenstrualCycleRecord]:
    """Returns menstrual cycle records."""
    params = EventRecordQueryParams(
        start_datetime=parse_query_datetime(start_date),
        end_datetime=parse_query_end_datetime(end_date),
        cursor=cursor,
        limit=limit,
        provider=provider,
        source=source,
        device_model=device_model,
        data_source_id=data_source_id,
    )
    return event_record_service.get_menstrual_cycles(db, user_id, params)


@router.get("/users/{user_id}/events/meals")
def list_meals(
    user_id: UUID,
    start_date: DateTimeQueryParam,
    end_date: DateTimeQueryParam,
    db: DbSession,
    _api_key: ApiKeyDep,
    cursor: str | None = None,
    limit: PageLimitQueryParam = DEFAULT_PAGE_SIZE,
    provider: ProviderName | None = None,
    source: str | None = None,
    device_model: str | None = None,
    data_source_id: UUID | None = None,
) -> PaginatedResponse[Meal]:
    """Returns meals (nutrition entries)."""
    params = EventRecordQueryParams(
        start_datetime=parse_query_datetime(start_date),
        end_datetime=parse_query_end_datetime(end_date),
        cursor=cursor,
        limit=limit,
        provider=provider,
        source=source,
        device_model=device_model,
        data_source_id=data_source_id,
    )
    return event_record_service.get_meals(db, user_id, params)


@router.get("/users/{user_id}/events/reproductive-health")
def list_reproductive_health(
    user_id: UUID,
    start_date: DateTimeQueryParam,
    end_date: DateTimeQueryParam,
    db: DbSession,
    _api_key: ApiKeyDep,
    entry_type: Annotated[
        ReproductiveHealthType | None, Query(alias="type", description="Return only entries of this type.")
    ] = None,
    cursor: str | None = None,
    limit: PageLimitQueryParam = DEFAULT_PAGE_SIZE,
    provider: ProviderName | None = None,
    source: str | None = None,
    device_model: str | None = None,
    data_source_id: UUID | None = None,
) -> PaginatedResponse[ReproductiveHealthRecord]:
    """Returns reproductive health entries from phone health stores (Apple Health, Health Connect).

    Each entry is one record the user or an app logged: menstrual flow, a menstrual period, spotting,
    cervical mucus, an ovulation, pregnancy or progesterone test, sexual activity, contraceptive use,
    pregnancy, lactation, or a cycle deviation Apple Health detected. This is sensitive data: it reaches
    Open Wearables only for the types your app requested and the user allowed on the phone.

    An entry is returned when it overlaps the date range, so a period that started before
    `start_date` or a pregnancy that ends after `end_date` is still included.
    """
    params = EventRecordQueryParams(
        start_datetime=parse_query_datetime(start_date),
        end_datetime=parse_query_end_datetime(end_date),
        cursor=cursor,
        limit=limit,
        provider=provider,
        source=source,
        device_model=device_model,
        data_source_id=data_source_id,
        entry_type=entry_type,
    )
    return event_record_service.get_reproductive_health(db, user_id, params)


@router.get("/users/{user_id}/events/symptoms")
def list_symptoms(
    user_id: UUID,
    start_date: DateTimeQueryParam,
    end_date: DateTimeQueryParam,
    db: DbSession,
    _api_key: ApiKeyDep,
    entry_type: Annotated[
        SymptomType | None, Query(alias="type", description="Return only entries of this type.")
    ] = None,
    cursor: str | None = None,
    limit: PageLimitQueryParam = DEFAULT_PAGE_SIZE,
    provider: ProviderName | None = None,
    source: str | None = None,
    device_model: str | None = None,
    data_source_id: UUID | None = None,
) -> PaginatedResponse[SymptomRecord]:
    """Returns symptoms the user, or an app, logged in Apple Health: headache, fatigue, mood changes, ...

    `value` says how strong the symptom was. `not_present` is an entry too: the user logged that they do
    not have the symptom, so leave it out when you count occurrences. This is sensitive data: it reaches
    Open Wearables only for the types your app requested and the user allowed on the phone.

    An entry is returned when it overlaps the date range, so a symptom that started before `start_date`
    or ends after `end_date` is still included.
    """
    params = EventRecordQueryParams(
        start_datetime=parse_query_datetime(start_date),
        end_datetime=parse_query_end_datetime(end_date),
        cursor=cursor,
        limit=limit,
        provider=provider,
        source=source,
        device_model=device_model,
        data_source_id=data_source_id,
        entry_type=entry_type,
    )
    return event_record_service.get_symptoms(db, user_id, params)


@router.get("/users/{user_id}/events/health-events")
def list_health_events(
    user_id: UUID,
    start_date: DateTimeQueryParam,
    end_date: DateTimeQueryParam,
    db: DbSession,
    _api_key: ApiKeyDep,
    entry_type: Annotated[
        HealthEventType | None, Query(alias="type", description="Return only entries of this type.")
    ] = None,
    cursor: str | None = None,
    limit: PageLimitQueryParam = DEFAULT_PAGE_SIZE,
    provider: ProviderName | None = None,
    source: str | None = None,
    device_model: str | None = None,
    data_source_id: UUID | None = None,
) -> PaginatedResponse[HealthEventRecord]:
    """Returns health events from Apple Health.

    These are alerts the iPhone or Apple Watch raised (high or low heart rate, irregular rhythm, possible
    hypertension or sleep apnea, low cardio fitness, walking steadiness, loud audio) and what it logged as
    an event of its own: stand hours, handwashing, toothbrushing and mindful sessions. They reach Open
    Wearables only for the types your app requested and the user allowed on the phone.

    An event is returned when it overlaps the date range, so a mindful session that started before
    `start_date` is still included.
    """
    params = EventRecordQueryParams(
        start_datetime=parse_query_datetime(start_date),
        end_datetime=parse_query_end_datetime(end_date),
        cursor=cursor,
        limit=limit,
        provider=provider,
        source=source,
        device_model=device_model,
        data_source_id=data_source_id,
        entry_type=entry_type,
    )
    return event_record_service.get_health_events(db, user_id, params)


@router.delete("/users/{user_id}/events/workouts/{workout_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_workout(
    user_id: UUID,
    workout_id: UUID,
    db: DbSession,
    _api_key: ApiKeyDep,
) -> None:
    """Delete a workout session."""
    if not event_record_service.delete_event_record(db, user_id, workout_id, EventCategory.WORKOUT):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workout not found")


@router.delete("/users/{user_id}/events/sleep/{sleep_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_sleep_session(
    user_id: UUID,
    sleep_id: UUID,
    db: DbSession,
    _api_key: ApiKeyDep,
) -> None:
    """Delete a sleep session."""
    if not event_record_service.delete_event_record(db, user_id, sleep_id, EventCategory.SLEEP):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Sleep session not found")


@router.delete("/users/{user_id}/events/menstrual-cycles/{cycle_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_menstrual_cycle(
    user_id: UUID,
    cycle_id: UUID,
    db: DbSession,
    _api_key: ApiKeyDep,
) -> None:
    """Delete a menstrual cycle record."""
    if not event_record_service.delete_event_record(db, user_id, cycle_id, EventCategory.MENSTRUAL_CYCLE):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Menstrual cycle record not found")


@router.delete("/users/{user_id}/events/meals/{meal_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_meal(
    user_id: UUID,
    meal_id: UUID,
    db: DbSession,
    _api_key: ApiKeyDep,
) -> None:
    """Delete a meal together with its nutrients."""
    if not event_record_service.delete_event_record(db, user_id, meal_id, EventCategory.MEAL):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meal not found")


@router.delete("/users/{user_id}/events/reproductive-health/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_reproductive_health_entry(
    user_id: UUID,
    entry_id: UUID,
    db: DbSession,
    _api_key: ApiKeyDep,
) -> None:
    """Delete a reproductive health entry."""
    if not event_record_service.delete_event_record(db, user_id, entry_id, EventCategory.REPRODUCTIVE_HEALTH):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reproductive health entry not found")


@router.delete("/users/{user_id}/events/symptoms/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_symptom(
    user_id: UUID,
    entry_id: UUID,
    db: DbSession,
    _api_key: ApiKeyDep,
) -> None:
    """Delete a symptom entry."""
    if not event_record_service.delete_event_record(db, user_id, entry_id, EventCategory.SYMPTOM):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Symptom not found")


@router.delete("/users/{user_id}/events/health-events/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_health_event(
    user_id: UUID,
    entry_id: UUID,
    db: DbSession,
    _api_key: ApiKeyDep,
) -> None:
    """Delete a health event."""
    if not event_record_service.delete_event_record(db, user_id, entry_id, EventCategory.HEALTH_EVENT):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Health event not found")
