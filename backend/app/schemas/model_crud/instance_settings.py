from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, HttpUrl, ValidationInfo, field_validator

from app.constants.app_health_types import APP_HEALTH_TYPES, MAX_APP_SYNC_DAYS_BACK


class InstanceSettingsRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    organization_name: str | None = None
    logo_url: str | None = None
    support_email: EmailStr | None = None
    privacy_policy_url: str | None = None
    terms_url: str | None = None
    require_acceptance: bool = False
    legal_documents_version: int = 1
    app_health_types: list[str] | None = None
    app_sync_days_back: int | None = None
    updated_at: datetime | None = None


class InstanceSettingsUpdate(BaseModel):
    """Partial update: only the fields sent change, and an explicit null clears one."""

    organization_name: str | None = Field(None, max_length=100, description="Name shown to users of this instance")
    logo_url: HttpUrl | None = Field(None, max_length=2048, description="Absolute https URL of the logo")
    support_email: EmailStr | None = Field(None, description="Where users are told to write about problems")
    privacy_policy_url: HttpUrl | None = Field(
        None, max_length=2048, description="Absolute https URL of the organisation's privacy policy"
    )
    terms_url: HttpUrl | None = Field(None, max_length=2048, description="Absolute https URL of the terms of use")
    require_acceptance: bool | None = Field(
        None, description="Users must accept the documents in the app before connecting"
    )
    bump_legal_documents_version: bool = Field(
        False,
        description="Publish a new version of the documents without changing their URLs, "
        "so users who must accept them are asked again. A URL change bumps the version by itself.",
    )
    app_health_types: list[str] | None = Field(
        None,
        min_length=1,
        description="Health data types the Connect app asks for (names from GET /instance/app-health-types); "
        "null asks for every type the app knows",
    )
    app_sync_days_back: int | None = Field(
        None,
        ge=1,
        le=MAX_APP_SYNC_DAYS_BACK,
        description="Days of history the Connect app's first sync reads; null reads all of it",
    )

    @field_validator("organization_name", "logo_url", "support_email", "privacy_policy_url", "terms_url", mode="before")
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        return (value.strip() or None) if isinstance(value, str) else value

    @field_validator("logo_url", "privacy_policy_url", "terms_url")
    @classmethod
    def _https_only(cls, value: HttpUrl | None, info: ValidationInfo) -> HttpUrl | None:
        # Opened by phones on any network; plain http would be blocked or leak the request.
        if value is not None and value.scheme != "https":
            raise ValueError(f"{info.field_name} must use https")
        return value

    @field_validator("app_health_types")
    @classmethod
    def _known_health_types(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if not set(value) <= set(APP_HEALTH_TYPES):
            raise ValueError("Unknown health data type; GET /api/v1/instance/app-health-types lists the known ones")
        # Catalog order without duplicates, so the same selection always reads back the same.
        return [t for t in APP_HEALTH_TYPES if t in value]


class InstanceInfo(BaseModel):
    """Public description of this instance, read by apps before a user connects to it.

    Additive-only: apps in the stores read this from instances of many versions, so
    fields are appended, never removed or repurposed.
    """

    name: str | None = Field(description="Organisation name; null when the administrator has not set one")
    logo_url: str | None = Field(description="Absolute https URL of the organisation logo")
    support_email: str | None = Field(description="Contact address for users of this instance")
    api_version: str = Field(description="Open Wearables version running on this instance")
    app_enabled: bool = Field(
        False,
        description="Whether the Open Wearables Connect app may connect users: the instance is registered "
        "and its admin email verified",
    )
    instance_id: UUID | None = Field(
        None,
        description="Registration id at the license server (not the telemetry id); null when not registered",
    )
    privacy_policy_url: str | None = Field(
        None, description="The organisation's privacy policy, to show before connecting"
    )
    terms_url: str | None = Field(None, description="The organisation's terms of use, to show before connecting")
    require_acceptance: bool = Field(
        False,
        description="The app must have the user accept the documents and report it "
        "(POST /sdk/users/{user_id}/legal-acceptance)",
    )
    legal_documents_version: int = Field(
        1,
        description="Current version of the documents; an app asks again when the version it accepted differs",
    )
    app_health_types: list[str] | None = Field(
        None,
        description="Health data types (mobile SDK HealthDataType names) the app asks the phone for; "
        "null asks for every type the app knows. An app skips names it does not know.",
    )
    app_sync_days_back: int | None = Field(
        None, description="Days of history the app's first sync reads; null reads all of it"
    )


class AppHealthTypeGroup(BaseModel):
    name: str
    types: list[str]
