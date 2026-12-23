import httpx

from app.config import settings
from app.schemas.auth import AuthenticationMethod
from app.schemas.enums import ProviderName
from app.schemas.model_crud.credentials import (
    OAuthTokenResponse,
    ProviderCredentials,
    ProviderEndpoints,
)
from app.services.providers.templates.base_oauth import BaseOAuthTemplate
from app.utils.exceptions import provider_error_from_response


class FitbitOAuth(BaseOAuthTemplate):
    """Fitbit OAuth 2.0 with PKCE implementation."""

    use_pkce: bool = True
    auth_method: AuthenticationMethod = AuthenticationMethod.BASIC_AUTH

    @property
    def endpoints(self) -> ProviderEndpoints:
        """OAuth endpoints for authorization and token exchange."""
        return ProviderEndpoints(
            authorize_url="https://www.fitbit.com/oauth2/authorize",
            token_url=f"{self.api_base_url}/oauth2/token",
        )

    @property
    def credentials(self) -> ProviderCredentials:
        """OAuth credentials from environment variables."""
        return ProviderCredentials(
            client_id=settings.fitbit_client_id or "",
            client_secret=(settings.fitbit_client_secret.get_secret_value() if settings.fitbit_client_secret else ""),
            redirect_uri=settings.oauth_redirect_uri(ProviderName.FITBIT),
            default_scope=settings.fitbit_default_scope,
        )

    def _get_provider_user_info(self, token_response: OAuthTokenResponse, user_id: str) -> dict[str, str | None]:
        """Fitbit includes user_id directly in the token response."""
        provider_user_id = token_response.model_extra.get("user_id") if token_response.model_extra else None
        return {
            "user_id": provider_user_id,
            "username": None,
        }

    def deregister_user(self, access_token: str, provider_user_id: str | None = None) -> None:
        """Call Fitbit's user deregistration endpoint to remove the app association."""
        try:
            response = httpx.post(
                f"{self.api_base_url}/oauth2/revoke",
                data={"token": access_token},
                headers=self._get_basic_auth_headers(),
                timeout=30.0,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            # 401/403/404 means the provider already revoked the token; the deletion still succeeds.
            raise provider_error_from_response(self.provider_name, e.response.status_code, e.response.text) from None
