import httpx

from app.config import settings
from app.schemas.enums import ProviderName
from app.schemas.model_crud.credentials import (
    OAuthTokenResponse,
    ProviderCredentials,
    ProviderEndpoints,
)
from app.services.providers.templates.base_oauth import BaseOAuthTemplate
from app.utils.exceptions import provider_error_from_response


class PolarOAuth(BaseOAuthTemplate):
    """Polar OAuth 2.0 implementation."""

    @property
    def endpoints(self) -> ProviderEndpoints:
        return ProviderEndpoints(
            authorize_url="https://flow.polar.com/oauth2/authorization",
            token_url="https://polarremote.com/v2/oauth2/token",
        )

    @property
    def credentials(self) -> ProviderCredentials:
        return ProviderCredentials(
            client_id=settings.polar_client_id or "",
            client_secret=(settings.polar_client_secret.get_secret_value() if settings.polar_client_secret else ""),
            redirect_uri=settings.oauth_redirect_uri(ProviderName.POLAR),
            default_scope=settings.polar_default_scope,
        )

    def _get_provider_user_info(self, token_response: OAuthTokenResponse, user_id: str) -> dict[str, str | None]:
        """Extracts Polar user ID from token response and registers user."""
        raw = token_response.model_extra.get("x_user_id") if token_response.model_extra else None
        provider_user_id = str(raw) if raw is not None else None

        if provider_user_id:
            self._register_user(token_response.access_token, user_id)

        return {"user_id": provider_user_id, "username": None}

    def _register_user(self, access_token: str, member_id: str) -> None:
        """Registers the user with Polar API."""

        try:
            register_url = f"{self.api_base_url}/v3/users"
            headers = {
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            payload = {"member-id": member_id}

            httpx.post(register_url, json=payload, headers=headers, timeout=10.0)
        except Exception:
            # Don't fail the entire flow - user might already be registered
            pass

    def deregister_user(self, access_token: str, provider_user_id: str | None = None) -> None:
        """Call Polar's user deregistration endpoint to remove the app association."""

        if not provider_user_id:
            raise ValueError("Polar deregistration requires provider_user_id")

        deregister_url = f"{self.api_base_url}/v3/users/{provider_user_id}"
        headers = {
            "Authorization": f"Bearer {access_token}",
        }
        try:
            response = httpx.delete(deregister_url, headers=headers, timeout=10.0)
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            # 401/403/404 means the provider already revoked the token; the deletion still succeeds.
            raise provider_error_from_response(self.provider_name, e.response.status_code, e.response.text) from None
