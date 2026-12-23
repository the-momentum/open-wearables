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


class StravaOAuth(BaseOAuthTemplate):
    """Strava OAuth 2.0 implementation."""

    @property
    def endpoints(self) -> ProviderEndpoints:
        """OAuth endpoints for authorization and token exchange."""
        return ProviderEndpoints(
            authorize_url=f"{self.api_base_url}/oauth/authorize",
            token_url=f"{self.api_base_url}/oauth/token",
        )

    @property
    def credentials(self) -> ProviderCredentials:
        """OAuth credentials from environment variables."""
        return ProviderCredentials(
            client_id=settings.strava_client_id or "",
            client_secret=(settings.strava_client_secret.get_secret_value() if settings.strava_client_secret else ""),
            redirect_uri=settings.oauth_redirect_uri(ProviderName.STRAVA),
            default_scope=settings.strava_default_scope,
        )

    # OAuth configuration
    use_pkce: bool = False  # Strava doesn't require PKCE
    auth_method: AuthenticationMethod = AuthenticationMethod.BODY  # Strava expects credentials in body

    def deregister_user(self, access_token: str, provider_user_id: str | None = None) -> None:
        """Revoke access and remove the app from the athlete's connected apps."""
        try:
            response = httpx.post(
                f"{self.api_base_url}/oauth/revoke",
                data={"token": access_token, "token_type_hint": "access_token"},
                headers=self._get_basic_auth_headers(),
                timeout=30.0,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            # 401/403/404 means the provider already revoked the token; the deletion still succeeds.
            raise provider_error_from_response(self.provider_name, e.response.status_code, e.response.text) from None

    def _get_provider_user_info(self, token_response: OAuthTokenResponse, user_id: str) -> dict[str, str | None]:
        """Fetches Strava athlete ID and username via API."""
        try:
            response = httpx.get(
                # hard-coded value - update with base template changes
                f"{self.api_base_url}/api/v3/athlete",
                headers={"Authorization": f"Bearer {token_response.access_token}"},
                timeout=30.0,
            )
            response.raise_for_status()
            athlete_data = response.json()
            provider_user_id = athlete_data.get("id")
            provider_user_id = str(provider_user_id) if provider_user_id is not None else None
            username = athlete_data.get("username")
            return {"user_id": provider_user_id, "username": username}
        except Exception:
            return {"user_id": None, "username": None}
