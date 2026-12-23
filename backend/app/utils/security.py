import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
from jose import jwt

from app.config import settings

RESERVED_CLAIMS = frozenset({"sub", "exp"})


def create_access_token(
    subject: str | Any,
    expires_delta: timedelta | None = None,
    **extra_claims: str,
) -> str:
    """Create a signed JWT for `subject`, expiring after `expires_delta`.

    Developer tokens carry only `sub` and `exp`. SDK user tokens add
    `scope="sdk"` and `app_id=<application id>` through `extra_claims`;
    `app.utils.auth` reads those two claims to route the request.

    `sub` and `exp` always come from the arguments: passing them as extra
    claims is a programming error and raises.
    """
    reserved = RESERVED_CLAIMS.intersection(extra_claims)
    if reserved:
        raise ValueError(f"Reserved JWT claims cannot be overridden: {', '.join(sorted(reserved))}")

    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(minutes=settings.access_token_expire_minutes)

    to_encode = {**extra_claims, "exp": expire, "sub": str(subject)}
    return jwt.encode(to_encode, settings.secret_key, algorithm=settings.algorithm)


# bcrypt reads at most 72 bytes of a password and raises for a longer one
BCRYPT_MAX_PASSWORD_BYTES = 72


def _bcrypt_password(password: str) -> bytes:
    """The bytes bcrypt hashes: the same for hashing and verifying, or a long password never matches its hash."""
    return password.encode("utf-8")[:BCRYPT_MAX_PASSWORD_BYTES]


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against a bcrypt hash."""
    return bcrypt.checkpw(_bcrypt_password(plain_password), hashed_password.encode("utf-8"))


def get_password_hash(password: str) -> str:
    """Generate bcrypt hash for a password."""
    return bcrypt.hashpw(_bcrypt_password(password), bcrypt.gensalt()).decode("utf-8")


def hash_api_key(api_key: str) -> str:
    """Return the SHA-256 hex digest of a raw API key.

    A plain (unsalted) hash is enough here: keys are generated with 128 bits of entropy,
    so they cannot be brute-forced the way user-chosen passwords can, and a deterministic
    digest lets us look the key up with a single indexed query.
    """
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()
