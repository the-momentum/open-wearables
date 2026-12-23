"""Metadata endpoints: the public provider coverage matrix and the installed extensions."""

from contextlib import suppress
from functools import lru_cache

from fastapi import APIRouter

from app import __version__ as core_version
from app.extensions import LoadedExtension, get_extensions
from app.schemas.enums import ProviderName, SeriesType
from app.schemas.enums.health_score_category import HEALTH_SCORE_DESCRIPTION_BY_ENUM, HealthScoreCategory
from app.schemas.enums.series_types import (
    SERIES_TYPE_CATEGORY_BY_ENUM,
    SERIES_TYPE_DESCRIPTION_BY_ENUM,
    SERIES_TYPE_UNIT_BY_ENUM,
)
from app.schemas.model_crud.coverage import (
    CoverageResponse,
    HealthEventEntryType,
    HealthScore,
    MealField,
    MenstrualCycleField,
    ReproductiveHealthEntryType,
    SleepField,
    SymptomEntryType,
    TimeseriesCategory,
    TimeseriesMetric,
    WorkoutField,
)
from app.schemas.responses.extensions import ExtensionInfo, ExtensionsResponse
from app.services.api_key_service import ApiKeyDep
from app.services.providers.base_strategy import ProviderCoverage
from app.services.providers.factory import ProviderFactory

router = APIRouter()

_CATEGORY_ORDER = [
    "Heart & Cardiovascular",
    "Blood & Respiratory",
    "Body Composition",
    "Fitness Metrics",
    "Activity - Basic",
    "Activity - Distance",
    "Activity - Walking",
    "Activity - Running",
    "Activity - Swimming",
    "Activity - Generic",
    "Environmental",
    "Provider-Specific",
    "Nutrition",
    "Other",
]


def _build_coverage() -> CoverageResponse:
    factory = ProviderFactory()
    coverage_by_provider: dict[str, ProviderCoverage] = {}
    for name in ProviderName:
        # Skip sentinel providers (UNKNOWN/INTERNAL) that have no strategy.
        with suppress(ValueError):
            coverage_by_provider[name.value] = factory.get_provider(name.value).coverage
    providers = sorted(coverage_by_provider)

    # --- Timeseries grouped by category ---
    series_to_providers: dict[SeriesType, list[str]] = {}
    for provider, cov in coverage_by_provider.items():
        for st in cov.timeseries:
            series_to_providers.setdefault(st, []).append(provider)

    categories: dict[str, list[TimeseriesMetric]] = {}
    for st, prov_list in sorted(series_to_providers.items(), key=lambda x: x[0].value):
        cat = SERIES_TYPE_CATEGORY_BY_ENUM.get(st, "Other")
        unit = SERIES_TYPE_UNIT_BY_ENUM.get(st, "")
        description = SERIES_TYPE_DESCRIPTION_BY_ENUM.get(st, "")
        categories.setdefault(cat, []).append(
            TimeseriesMetric(code=st.value, unit=unit, description=description, providers=sorted(prov_list))
        )

    timeseries = [TimeseriesCategory(name=cat, metrics=categories[cat]) for cat in _CATEGORY_ORDER if cat in categories]

    # --- Workout fields ---
    workout_to_providers: dict[str, list[str]] = {}
    for provider, cov in coverage_by_provider.items():
        for f in cov.workout_fields:
            workout_to_providers.setdefault(f, []).append(provider)

    workout_fields = [
        WorkoutField(code=f, providers=sorted(prov_list)) for f, prov_list in sorted(workout_to_providers.items())
    ]

    # --- Sleep fields ---
    sleep_to_providers: dict[str, list[str]] = {}
    for provider, cov in coverage_by_provider.items():
        for f in cov.sleep_fields:
            sleep_to_providers.setdefault(f, []).append(provider)

    sleep_fields = [
        SleepField(code=f, providers=sorted(prov_list)) for f, prov_list in sorted(sleep_to_providers.items())
    ]

    # --- Menstrual cycle fields ---
    menstrual_to_providers: dict[str, list[str]] = {}
    for provider, cov in coverage_by_provider.items():
        for f in cov.menstrual_cycle_fields:
            menstrual_to_providers.setdefault(f, []).append(provider)

    menstrual_cycle_fields = [
        MenstrualCycleField(code=f, providers=sorted(prov_list))
        for f, prov_list in sorted(menstrual_to_providers.items())
    ]

    # --- Meal fields ---
    meal_to_providers: dict[str, list[str]] = {}
    for provider, cov in coverage_by_provider.items():
        for f in cov.meal_fields:
            meal_to_providers.setdefault(f, []).append(provider)

    meal_fields = [MealField(code=f, providers=sorted(prov_list)) for f, prov_list in sorted(meal_to_providers.items())]

    # --- Reproductive health, symptom and health event types ---
    reproductive_to_providers: dict[str, list[str]] = {}
    symptom_to_providers: dict[str, list[str]] = {}
    health_event_to_providers: dict[str, list[str]] = {}
    for provider, cov in coverage_by_provider.items():
        for entry_types, to_providers in (
            (cov.reproductive_health_types, reproductive_to_providers),
            (cov.symptom_types, symptom_to_providers),
            (cov.health_event_types, health_event_to_providers),
        ):
            for entry_type in entry_types:
                to_providers.setdefault(entry_type.value, []).append(provider)

    reproductive_health_types = [
        ReproductiveHealthEntryType(code=code, providers=sorted(prov_list))
        for code, prov_list in sorted(reproductive_to_providers.items())
    ]
    symptom_types = [
        SymptomEntryType(code=code, providers=sorted(prov_list))
        for code, prov_list in sorted(symptom_to_providers.items())
    ]
    health_event_types = [
        HealthEventEntryType(code=code, providers=sorted(prov_list))
        for code, prov_list in sorted(health_event_to_providers.items())
    ]

    # --- Health scores ---
    score_to_providers: dict[str, list[str]] = {}
    for provider, cov in coverage_by_provider.items():
        for score in cov.health_scores:
            score_to_providers.setdefault(score.value, []).append(provider)

    health_scores = [
        HealthScore(
            code=score,
            description=HEALTH_SCORE_DESCRIPTION_BY_ENUM.get(HealthScoreCategory(score), ""),
            providers=sorted(prov_list),
        )
        for score, prov_list in sorted(score_to_providers.items())
    ]

    return CoverageResponse(
        providers=providers,
        timeseries=timeseries,
        workout_fields=workout_fields,
        sleep_fields=sleep_fields,
        menstrual_cycle_fields=menstrual_cycle_fields,
        meal_fields=meal_fields,
        reproductive_health_types=reproductive_health_types,
        symptom_types=symptom_types,
        health_event_types=health_event_types,
        health_scores=health_scores,
    )


@lru_cache(maxsize=1)
def _coverage() -> CoverageResponse:
    """Coverage is static; build it once on first request (not at import time)."""
    return _build_coverage()


@router.get(
    "/meta/coverage",
    summary="Provider data coverage matrix",
    tags=["External: Meta"],
)
def get_coverage() -> CoverageResponse:
    return _coverage()


def _extension_info(loaded: LoadedExtension) -> ExtensionInfo:
    ext = loaded.extension
    return ExtensionInfo(
        name=loaded.name,
        display_name=ext.display_name if ext else "",
        version=ext.version if ext else "",
        requires_core=ext.requires_core if ext else "",
        active=loaded.active,
        error=loaded.error,
    )


@router.get(
    "/meta/extensions",
    summary="Installed extensions",
    tags=["External: Meta"],
)
def list_extensions(_api_key: ApiKeyDep) -> ExtensionsResponse:
    """Every installed extension and whether it loaded; ``error`` says why one did not."""
    return ExtensionsResponse(
        core_version=core_version,
        extensions=[_extension_info(loaded) for loaded in get_extensions()],
    )
