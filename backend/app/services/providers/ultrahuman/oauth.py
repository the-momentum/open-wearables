"""Ultrahuman Ring Air OAuth 2.0 implementation."""

import httpx

from app.config import settings
from app.repositories.user_connection_repository import UserConnectionRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import AuthenticationMethod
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


class UltrahumanOAuth(BaseOAuthTemplate):
    """Ultrahuman Partnership API OAuth 2.0 implementation.

    Ultrahuman uses standard OAuth 2.0 with authorization code grant.
    API documentation: https://vision.ultrahuman.com/developer-docs
    """

    def __init__(
        self,
        user_repo: UserRepository,
        connection_repo: UserConnectionRepository,
        provider_name: str,
        api_base_url: str,
    ):
        super().__init__(user_repo, connection_repo, provider_name, api_base_url)

    @property
    def endpoints(self) -> ProviderEndpoints:
        """OAuth endpoints for authorization and token exchange."""
        return ProviderEndpoints(
            authorize_url="https://auth.ultrahuman.com/authorise",
            token_url="https://partner.ultrahuman.com/api/partners/oauth/token",
        )

    @property
    def credentials(self) -> ProviderCredentials:
        """OAuth credentials from environment variables."""
        return ProviderCredentials(
            client_id=settings.ultrahuman_client_id or "",
            client_secret=(
                settings.ultrahuman_client_secret.get_secret_value() if settings.ultrahuman_client_secret else ""
            ),
            redirect_uri=settings.oauth_redirect_uri(ProviderName.ULTRAHUMAN),
            default_scope=settings.ultrahuman_default_scope,
        )

    # OAuth configuration
    use_pkce = False  # Ultrahuman doesn't require PKCE
    auth_method = AuthenticationMethod.BODY  # Credentials in request body

    def _get_provider_user_info(self, token_response: OAuthTokenResponse, user_id: str) -> dict[str, str | None]:
        """Fetches Ultrahuman user profile via API.

        Returns user ID and username from Ultrahuman profile data.
        Endpoint: /user_data/user_info
        """
        try:
            profile_response = httpx.get(
                f"{self.api_base_url}/user_data/user_info",
                headers={"Authorization": f"Bearer {token_response.access_token}"},
                timeout=30.0,
            )
            profile_response.raise_for_status()
            profile_data = profile_response.json()
            provider_user_id = profile_data.get("user_id")
            provider_username = profile_data.get("username") or profile_data.get("email")
            return {
                "user_id": str(provider_user_id) if provider_user_id else None,
                "username": provider_username,
            }
        except httpx.HTTPError as e:
            logger.error(
                "HTTP error fetching Ultrahuman user profile", exc_info=e, provider="ultrahuman", user_id=user_id
            )
            return {"user_id": None, "username": None}
        except Exception as e:
            logger.error(
                "Unexpected error fetching Ultrahuman user profile",
                exc_info=e,
                provider="ultrahuman",
                user_id=user_id,
            )
            return {"user_id": None, "username": None}

    def deregister_user(self, access_token: str, provider_user_id: str | None = None) -> None:
        """Revoke Ultrahuman OAuth access for this user."""

        try:
            response = httpx.post(
                "https://partner.ultrahuman.com/api/partners/oauth/revoke",
                data={
                    "token": access_token,
                    "client_id": self.credentials.client_id,
                    "client_secret": self.credentials.client_secret,
                },
                timeout=30.0,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            # 401/403/404 means the provider already revoked the token; the deletion still succeeds.
            raise provider_error_from_response(self.provider_name, e.response.status_code, e.response.text) from None
