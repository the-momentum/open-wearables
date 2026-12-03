from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm

from app.config import DEFAULT_ADMIN_PASSWORD, settings
from app.database import DbSession
from app.schemas.auth import PasswordChangePrompt, PasswordPolicy, TokenResponse
from app.schemas.model_crud.user_management import DeveloperRead, DeveloperUpdate, PasswordChange
from app.services import DeveloperDep, developer_service, refresh_token_service
from app.utils import login_throttle
from app.utils.config_utils import EnvironmentType
from app.utils.problem import problem_doc
from app.utils.security import create_access_token, verify_password
from app.utils.structured_logging import get_logger

router = APIRouter()
logger = get_logger(__name__)


def _password_change_prompt(password: str) -> PasswordChangePrompt | None:
    """The seeded default is public, so an account still using it must be told to change it."""
    if password != DEFAULT_ADMIN_PASSWORD:
        return None
    if settings.environment == EnvironmentType.PRODUCTION:
        return PasswordChangePrompt.REQUIRED
    return PasswordChangePrompt.RECOMMENDED


@router.post(
    "/login",
    responses={
        **problem_doc(
            401, "Incorrect email or password, or a field missing from the form", "Incorrect email or password"
        ),
        **problem_doc(429, "Too many failed attempts for this email", "Too many failed login attempts"),
    },
)
def login(
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    db: DbSession,
) -> TokenResponse:
    """Authenticate developer and return access token with refresh token."""
    if wait := login_throttle.count_attempt(form_data.username):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts. Try again later.",
            headers={"Retry-After": str(wait)},
        )

    # The default is public, so in production it must never yield a session - not even one
    # that only allows a password change, since whoever logs in first could set their own.
    # Checked before the account lookup so the response does not reveal who still uses it.
    if settings.environment == EnvironmentType.PRODUCTION and form_data.password == DEFAULT_ADMIN_PASSWORD:
        logger.warning(
            "Rejected a production login with the default admin password", action="default_admin_password_login_refused"
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Signing in with the default password is disabled in production. Set the ADMIN_EMAIL and "
                "ADMIN_PASSWORD environment variables on the backend (backend/config/.env or your hosting "
                "provider's settings) to this account's email and a new password, then restart the backend."
            ),
        )

    developer = developer_service.get_by_email(db, form_data.username)
    if not developer:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not verify_password(form_data.password, developer.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    login_throttle.clear(form_data.username)
    access_token = create_access_token(subject=str(developer.id))
    refresh_token = refresh_token_service.create_developer_refresh_token(db, developer.id)

    return TokenResponse(
        access_token=access_token,
        token_type="bearer",
        refresh_token=refresh_token,
        expires_in=settings.access_token_expire_minutes * 60,
        password_change=_password_change_prompt(form_data.password),
    )


@router.post("/logout")
def logout(_developer: DeveloperDep):
    """Logout developer. Revoke the refresh token with POST /api/v1/token/revoke."""
    return {"message": "Successfully logged out"}


@router.get("/password-policy")
def get_password_policy() -> PasswordPolicy:
    """Public: the invitation page has no session yet, and the rule itself is no secret."""
    return PasswordPolicy(min_length=settings.min_password_length)


@router.post("/change-password")
def change_password(
    payload: PasswordChange,
    db: DbSession,
    developer: DeveloperDep,
):
    """Change password for the current authenticated developer."""
    # Verify the current password
    if not verify_password(payload.current_password, developer.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Incorrect current password",
        )

    # Update using existing developer_service logic
    developer_service.update_developer_info(
        db, developer.id, DeveloperUpdate(password=payload.new_password), raise_404=True
    )

    return {"message": "Password updated successfully"}


@router.get("/me", response_model=DeveloperRead)
def get_current_developer_info(db: DbSession, developer: DeveloperDep):
    """Get current authenticated developer."""
    return developer


@router.patch("/me", response_model=DeveloperRead)
def update_current_developer(
    payload: DeveloperUpdate,
    db: DbSession,
    developer: DeveloperDep,
):
    """Update current authenticated developer."""
    return developer_service.update_developer_info(db, developer.id, payload)
