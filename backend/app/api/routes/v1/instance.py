"""The instance's identity: public info for apps and the settings an administrator edits."""

from fastapi import APIRouter

from app.database import DbSession
from app.schemas.model_crud.instance_settings import (
    AppHealthTypeGroup,
    InstanceInfo,
    InstanceSettingsRead,
    InstanceSettingsUpdate,
)
from app.services import DeveloperDep
from app.services.instance_service import instance_service

router = APIRouter()


@router.get("/info", tags=["External: Instance"])
def get_instance_info(db: DbSession) -> InstanceInfo:
    """Who runs this instance, for an app to show before a user connects.

    Public: an app calls it with nothing but the server address from an invitation,
    and a dashboard address typed by mistake fails here instead of at redeem.
    """
    return instance_service.get_info(db)


@router.get("/settings", tags=["Internal: Instance"])
def get_instance_settings(db: DbSession, _developer: DeveloperDep) -> InstanceSettingsRead:
    return instance_service.get_settings(db)


@router.patch("/settings", tags=["Internal: Instance"])
def update_instance_settings(
    payload: InstanceSettingsUpdate, db: DbSession, _developer: DeveloperDep
) -> InstanceSettingsRead:
    return instance_service.update_settings(db, payload)


@router.get("/app-health-types", tags=["Internal: Instance"])
def list_app_health_types(_developer: DeveloperDep) -> list[AppHealthTypeGroup]:
    """Health data types the Connect app can ask for, grouped, to pick from in the settings."""
    return instance_service.get_app_health_types()
