from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, status

from app.config import settings
from app.database import DbSession
from app.models import Developer
from app.schemas.model_crud.credentials import (
    InvitationCodeRedeemResponse,
    InvitationCodeValidateResponse,
    InvitationEmailRequest,
    InvitationEmailSent,
    UserInvitationCodeGenerated,
    UserInvitationCodeRedeem,
)
from app.services import DeveloperDep
from app.services.user_invitation_code_service import user_invitation_code_service
from app.utils.auth import DeveloperOptionalDep, validate_api_key
from app.utils.rate_limit import rate_limit

router = APIRouter()

# Validate and redeem share one budget: guessing works through either.
_code_attempts = Depends(rate_limit("invitation_code", limit=lambda: settings.invitation_code_rate_limit_per_minute))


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
) -> UserInvitationCodeGenerated:
    """Generate a single-use invitation code for standalone SDK onboarding.

    Issues a single-use code that a mobile app can redeem (via
    `POST /api/v1/invitation-code/redeem`) to receive SDK access and refresh
    tokens - without your backend having to mint and forward a token itself.
    Any previously generated codes for this user are marked as expired.

    The response also carries `invite_url`, a link that opens the Open Wearables
    Connect app with this server and code filled in, and `qr_svg`, the same link
    as a QR code to show on screen or print.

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


@router.post("/users/{user_id}/invitation-code/email")
def email_invitation_code(
    user_id: UUID,
    db: DbSession,
    _developer: DeveloperDep,
    payload: InvitationEmailRequest | None = None,
) -> InvitationEmailSent:
    """Email the user's current invitation code for the Open Wearables Connect app.

    Sends the code generated last (the one the dashboard shows) with a button that opens
    the app, the invitation link as an attached QR code for reading on a computer, and the
    server and code for typing in by hand. Goes to `email`, or to the user's own address.
    404 without an active code; 503 when email is not configured or sending fails.
    """
    return user_invitation_code_service.email(db, user_id, payload.email if payload else None)


@router.post(
    "/invitation-code/validate",
    dependencies=[_code_attempts],
)
def validate_invitation_code(
    payload: UserInvitationCodeRedeem,
    db: DbSession,
) -> InvitationCodeValidateResponse:
    """Check that an invitation code can still be redeemed, without using it up.

    Public endpoint (no authentication required). Lets an app show a confirmation
    screen - who invited the user, until when the code is valid - before anything
    is exchanged. Returns 404 for an unknown, used, revoked or expired code, the
    same as redeem.

    The code is accepted as issued (`K7M4Q9XP`) or as displayed (`K7M4-Q9XP`), in
    any letter case. Validate and redeem share a limit of attempts per client IP
    (`INVITATION_CODE_RATE_LIMIT_PER_MINUTE`, default 60); over it they return 429.
    """
    return user_invitation_code_service.validate(db, payload.code)


@router.post(
    "/invitation-code/redeem",
    dependencies=[_code_attempts],
)
def redeem_invitation_code(
    payload: UserInvitationCodeRedeem,
    db: DbSession,
) -> InvitationCodeRedeemResponse:
    """Redeem a single-use invitation code for SDK tokens.

    Public endpoint (no authentication required). Exchanges a valid, non-expired,
    single-use invitation code for `access_token`, `refresh_token`, and `user_id`.
    The returned token is write-only to the `/sdk/*` endpoints. A code can be
    redeemed once, also when two requests race for it. Shares the per-IP attempt
    limit with validate.

    This backs the standalone onboarding flow used by the Open Wearables app and
    the SDK example apps. It is not the standard integration path - if your app
    has its own backend, mint and forward a token with
    `POST /api/v1/users/{user_id}/token` instead of redeeming codes on the client.
    """
    return user_invitation_code_service.redeem(db, payload.code)
