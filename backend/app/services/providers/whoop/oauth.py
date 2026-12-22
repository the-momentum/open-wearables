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


class WhoopOAuth(BaseOAuthTemplate):
    """Whoop OAuth 2.0 implementation."""

    @property
    def endpoints(self) -> ProviderEndpoints:
        """OAuth endpoints for authorization and token exchange."""
        return ProviderEndpoints(
            authorize_url="https://api.prod.whoop.com/oauth/oauth2/auth",
            token_url="https://api.prod.whoop.com/oauth/oauth2/token",
        )

    @property
    def credentials(self) -> ProviderCredentials:
        """OAuth credentials from environment variables."""
        return ProviderCredentials(
            client_id=settings.whoop_client_id or "",
            client_secret=(settings.whoop_client_secret.get_secret_value() if settings.whoop_client_secret else ""),
            redirect_uri=settings.oauth_redirect_uri(ProviderName.WHOOP),
            default_scope=settings.whoop_default_scope,
        )

    # OAuth configuration
    use_pkce: bool = False  # Whoop doesn't require PKCE
    auth_method: AuthenticationMethod = AuthenticationMethod.BODY  # Based on Whoop API docs, credentials in body

    def _get_provider_user_info(self, token_response: OAuthTokenResponse, user_id: str) -> dict[str, str | None]:
        """Fetches Whoop user ID via API."""
        try:
            # Whoop API endpoint to get user info
            user_info_response = httpx.get(
                f"{self.api_base_url}/v2/user/profile/basic",
                headers={"Authorization": f"Bearer {token_response.access_token}"},
                timeout=30.0,
            )
            user_info_response.raise_for_status()
            user_data = user_info_response.json()
            # Whoop API returns: user_id, email, first_name, last_name
            provider_user_id = user_data.get("user_id")
            provider_user_id = str(provider_user_id) if provider_user_id is not None else None

            logger.info(
                "Fetched Whoop user profile",
                provider="whoop",
                task="get_provider_user_info",
                user_id=user_id,
            )
            return {"user_id": provider_user_id, "username": None}
        except Exception as e:
            logger.error(
                "Failed to fetch Whoop user profile",
                provider="whoop",
                task="get_provider_user_info",
                user_id=user_id,
                error=str(e),
            )
            return {"user_id": None, "username": None}

    def deregister_user(self, access_token: str, provider_user_id: str | None = None) -> None:
        """Revoke WHOOP OAuth access for this user."""

        try:
            response = httpx.delete(
                f"{self.api_base_url}/v2/user/access",
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=30.0,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            # 401/403/404 means the provider already revoked the token; the deletion still succeeds.
            raise provider_error_from_response(self.provider_name, e.response.status_code, e.response.text) from None
