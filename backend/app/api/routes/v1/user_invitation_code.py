from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, status

from app.database import DbSession
from app.models import Developer
from app.schemas.model_crud.credentials import (
    InvitationCodeRedeemResponse,
    UserInvitationCodeRead,
    UserInvitationCodeRedeem,
)
from app.services.user_invitation_code_service import user_invitation_code_service
from app.utils.auth import DeveloperOptionalDep, validate_api_key

router = APIRouter()


def _issuing_developer_id(db: DbSession, developer: Developer | None, api_key: str | None) -> UUID:
    """The developer a code is issued by: the signed-in one, or the one who created the API key."""
    if developer:
        return developer.id
    if api_key:
        key = validate_api_key(db, api_key)
        if key.created_by is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This API key has no owner, so it cannot issue invitation codes. Create a new API key.",
            )
        return key.created_by
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required: provide JWT token or API key",
    )


@router.post(
    "/users/{user_id}/invitation-code",
    status_code=status.HTTP_201_CREATED,
)
def generate_invitation_code(
    user_id: UUID,
    db: DbSession,
    developer: DeveloperOptionalDep = None,
    x_open_wearables_api_key: Annotated[str | None, Header(alias="X-Open-Wearables-API-Key")] = None,
) -> UserInvitationCodeRead:
    """Generate a single-use invitation code for standalone SDK onboarding.

    Issues a single-use code that a mobile app can redeem (via
    `POST /api/v1/invitation-code/redeem`) to receive SDK access and refresh
    tokens - without your backend having to mint and forward a token itself.
    Any previously generated codes for this user are marked as expired.

    This is a convenience mechanism for apps with no backend of their own (for
    example the Open Wearables app or quick manual testing). It is not the
    standard integration path: if your app authenticates users against your own
    backend, mint a token directly with `POST /api/v1/users/{user_id}/token`
    instead.

    Requires developer authentication or an API key. With an API key, the code
    is recorded as issued by the developer who created the key.
    """
    issuer_id = _issuing_developer_id(db, developer, x_open_wearables_api_key)
    return user_invitation_code_service.generate(db, user_id, issuer_id)


@router.post(
    "/invitation-code/redeem",
)
def redeem_invitation_code(
    payload: UserInvitationCodeRedeem,
    db: DbSession,
) -> InvitationCodeRedeemResponse:
    """Redeem a single-use invitation code for SDK tokens.

    Public endpoint (no authentication required). Exchanges a valid, non-expired,
    single-use invitation code for `access_token`, `refresh_token`, and `user_id`.
    The returned token is write-only to the `/sdk/*` endpoints.

    This backs the standalone onboarding flow used by the Open Wearables app and
    the SDK example apps. It is not the standard integration path - if your app
    has its own backend, mint and forward a token with
    `POST /api/v1/users/{user_id}/token` instead of redeeming codes on the client.
    """
    return user_invitation_code_service.redeem(db, payload.code)
