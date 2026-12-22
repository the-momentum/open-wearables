import httpx

from app.config import settings
from app.schemas.auth import (
    AuthenticationMethod,
)
from app.schemas.enums import ProviderName
from app.schemas.model_crud.credentials import (
    OAuthTokenResponse,
    ProviderCredentials,
    ProviderEndpoints,
)
from app.services.providers.templates.base_oauth import BaseOAuthTemplate
from app.utils.exceptions import provider_error_from_response
from app.utils.structured_logging import get_logger

logger = get_logger(__name__)

GARMIN_PERMISSION_SUFFIXES: tuple[str, ...] = ("_EXPORT", "_IMPORT")


def is_garmin_permission_scope(scope: str | None) -> bool:
    """Return True if ``scope`` contains Garmin API permissions rather than OAuth token scopes.

    Garmin's ``/user/permissions`` endpoint and ``userPermissionsChange`` webhooks use
    ``*_EXPORT`` / ``*_IMPORT`` identifiers (e.g. ``ACTIVITY_EXPORT``, ``HEALTH_EXPORT``,
    ``HISTORICAL_DATA_EXPORT``), whereas Garmin OAuth token responses return ``*_READ`` /
    ``*_WRITE`` scopes (e.g. ``PARTNER_READ``, ``CONNECT_READ``).
    """
    if not scope:
        return False
    return any(token.endswith(GARMIN_PERMISSION_SUFFIXES) for token in scope.split())


class GarminOAuth(BaseOAuthTemplate):
    """Garmin OAuth 2.0 with PKCE implementation."""

    @property
    def endpoints(self) -> ProviderEndpoints:
        return ProviderEndpoints(
            authorize_url="https://connect.garmin.com/oauth2Confirm",
            token_url="https://diauth.garmin.com/di-oauth2-service/oauth/token",
        )

    @property
    def credentials(self) -> ProviderCredentials:
        return ProviderCredentials(
            client_id=settings.garmin_client_id or "",
            client_secret=(settings.garmin_client_secret.get_secret_value() if settings.garmin_client_secret else ""),
            redirect_uri=settings.oauth_redirect_uri(ProviderName.GARMIN),
            default_scope=settings.garmin_default_scope,
        )

    use_pkce = True
    auth_method = AuthenticationMethod.BODY
    # Garmin API permissions come from /user/permissions and userPermissionsChange webhooks,
    # not from OAuth token scopes (e.g. PARTNER_READ/CONNECT_READ).
    use_token_scope_fallback = False

    def _is_valid_stored_scope(self, scope: str) -> bool:
        return is_garmin_permission_scope(scope)

    def deregister_user(self, access_token: str, provider_user_id: str | None = None) -> None:
        """Call Garmin's user deregistration endpoint to remove the app association."""
        try:
            response = httpx.delete(
                f"{self.api_base_url}/partner-gateway/rest/user/registration",
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=30.0,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            # 401/403/404 means the provider already revoked the token; the deletion still succeeds.
            raise provider_error_from_response(self.provider_name, e.response.status_code, e.response.text) from None

    def get_user_id(self, access_token: str) -> str | None:
        response = httpx.get(
            f"{self.api_base_url}/partner-gateway/rest/user/id",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=30.0,
        )
        response.raise_for_status()
        return response.json().get("userId")

    def _get_provider_user_info(self, token_response: OAuthTokenResponse, user_id: str) -> dict[str, str | None]:
        """Fetches Garmin user ID and API permissions."""
        # Fetch user ID (critical - fail returns all None)
        try:
            user_id_response = httpx.get(
                f"{self.api_base_url}/partner-gateway/rest/user/id",
                headers={"Authorization": f"Bearer {token_response.access_token}"},
                timeout=30.0,
            )
            user_id_response.raise_for_status()
            provider_user_id = user_id_response.json().get("userId")
        except Exception:
            return {"user_id": None, "username": None, "scope": None}

        # Fetch permissions (best-effort - fail returns scope as None)
        scope: str | None = None
        try:
            permissions_response = httpx.get(
                f"{self.api_base_url}/partner-gateway/rest/user/permissions",
                headers={"Authorization": f"Bearer {token_response.access_token}"},
                timeout=30.0,
            )
            permissions_response.raise_for_status()
            data = permissions_response.json()
            # Response format: {"permissions": ["ACTIVITY_EXPORT", "HEALTH_EXPORT", ...]}
            permissions = data.get("permissions", [])
            if permissions:
                scope = " ".join(sorted(permissions))
        except Exception as e:
            logger.warning(
                "Failed to fetch Garmin permissions, will retry via webhook",
                provider="garmin",
                provider_user_id=provider_user_id,
                exc_info=e,
            )

        return {"user_id": provider_user_id, "username": None, "scope": scope}
