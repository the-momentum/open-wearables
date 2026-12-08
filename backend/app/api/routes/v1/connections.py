import contextlib
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status

from app.constants.sdk_providers import SDK_PROVIDER_ALIASES
from app.database import DbSession
from app.models import ProviderSetting
from app.schemas.auth import ConnectionStatus, LiveSyncMode, SDKAuthContext
from app.schemas.enums import ProviderName
from app.schemas.model_crud.user_management import UserConnectionWithCapabilities
from app.services import ApiKeyDep, user_connection_service
from app.services.provider_settings_service import provider_settings_service
from app.services.providers.factory import ProviderFactory
from app.utils.auth import CombinedAuthDep, SdkUserDep
from app.utils.exceptions import unknown_provider

router = APIRouter()
factory = ProviderFactory()


def _with_capabilities(
    conn: object,
    settings_map: dict[str, ProviderSetting],
    linked_user_ids: list | None = None,
) -> UserConnectionWithCapabilities:
    enriched = UserConnectionWithCapabilities.model_validate(conn)
    with contextlib.suppress(ValueError):
        strategy = factory.get_provider(enriched.provider)
        caps = strategy.capabilities
        enriched.icon_url = strategy.icon_url
        enriched.max_historical_days = caps.max_historical_days
        enriched.rest_pull = caps.rest_pull
        enriched.webhook_stream = caps.webhook_stream
        enriched.webhook_ping = caps.webhook_ping
        enriched.webhook_callback = caps.webhook_callback
        setting = settings_map.get(enriched.provider)
        mode = (
            setting.live_sync_mode
            if (setting and setting.live_sync_mode is not None)
            else strategy.default_live_sync_mode
        )
        # ORM yields a plain str and attribute assignment skips validation; coerce to the enum
        enriched.live_sync_mode = LiveSyncMode(mode) if mode is not None else None
    if linked_user_ids:
        enriched.linked_user_ids = linked_user_ids
    return enriched


@router.get("/users/{user_id}/connections", response_model=list[UserConnectionWithCapabilities])
def get_connections_endpoint(
    user_id: UUID,
    db: DbSession,
    _api_key: ApiKeyDep,
):
    """Get all connections for a user, enriched with provider capability metadata."""
    return _connections(db, user_id)


@router.get("/sdk/users/{user_id}/connections", response_model=list[UserConnectionWithCapabilities])
def get_own_connections_endpoint(user_id: SdkUserDep, db: DbSession):
    """The user's own connections, for an app's list of sources (statuses, Reconnect).

    Takes the user's SDK token; the provider tokens themselves are never returned.
    """
    return _connections(db, user_id, include_linked=False)


def _connections(db: DbSession, user_id: UUID, include_linked: bool = True) -> list[UserConnectionWithCapabilities]:
    # Linked ids are other users' ids: never for the user's own app.
    settings_map = provider_settings_service.get_settings_map(db)
    connections = user_connection_service.get_connections_by_user(db, user_id)
    provider_pairs = [
        (c.provider, c.provider_user_id)
        for c in connections
        if include_linked and c.provider_user_id and c.status == ConnectionStatus.ACTIVE
    ]
    linked_map = user_connection_service.get_linked_user_ids(db, user_id, provider_pairs)
    return [
        _with_capabilities(
            conn,
            settings_map,
            linked_map.get((conn.provider, conn.provider_user_id)) if conn.provider_user_id else None,
        )
        for conn in connections
    ]


def _resolve_disconnect_provider(slug: str, auth: SDKAuthContext) -> ProviderName:
    """Resolve the path segment, applying the SDK legacy alias only for SDK-token callers.

    Deployed Android SDK versions still send ``google`` for Health Connect, while for
    non-SDK callers ``google`` is ambiguous against ``google_health`` and stays rejected.
    """
    canonical = SDK_PROVIDER_ALIASES.get(slug.lower(), slug) if auth.auth_type == "sdk_token" else slug
    try:
        return ProviderName(canonical)
    except ValueError:
        raise unknown_provider(slug, ("path", "provider"), (p.value for p in ProviderName)) from None


@router.delete("/users/{user_id}/connections/{provider}", status_code=status.HTTP_204_NO_CONTENT)
def disconnect_provider_endpoint(
    user_id: UUID,
    provider: str,
    db: DbSession,
    auth: CombinedAuthDep,
) -> Response:
    """Disconnect a user from a provider, revoking the connection and clearing tokens.

    Also takes an SDK user token, for that user's own connections only. On an SDK-fed provider
    it reports a sign-out the local-only ``signOut()`` would otherwise hide, so nothing is
    deregistered. On a cloud provider it is the user disconnecting the account in the app, so
    the user is deregistered from the provider's API as from the dashboard.
    """
    if auth.auth_type == "sdk_token" and auth.user_id != user_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Token does not match user_id")

    provider_name = _resolve_disconnect_provider(provider, auth)
    strategy = ProviderFactory().get_provider(provider_name.value)

    if auth.auth_type != "sdk_token":
        user_connection_service.disconnect(db, user_id, provider_name.value, oauth=strategy.oauth)
    elif strategy.capabilities.client_sdk:
        user_connection_service.disconnect(db, user_id, provider_name.value, oauth=None, reason="sdk_sign_out")
    else:
        user_connection_service.disconnect(
            db, user_id, provider_name.value, oauth=strategy.oauth, reason="app_disconnect"
        )

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/users/{user_id}/connections/{provider}/data", status_code=status.HTTP_204_NO_CONTENT)
def delete_provider_data_endpoint(
    user_id: UUID,
    provider: ProviderName,
    db: DbSession,
    _api_key: ApiKeyDep,
) -> Response:
    """Delete all of a user's data for a provider and revoke the connection."""
    strategy = ProviderFactory().get_provider(provider.value)
    user_connection_service.purge_provider_data(db, user_id, provider.value, oauth=strategy.oauth)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
