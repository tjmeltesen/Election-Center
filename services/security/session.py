"""Session management service.

Handles secure session creation, validation, and revocation using the `session` table.
"""

import os
from datetime import datetime, timedelta, timezone
from typing import Any

from models.users.session import Session
from services.security.hashing import generate_token, hash_token
from services.logger import get_logger

DEFAULT_SESSION_TIMEOUT_MINUTES = 30
logger = get_logger(__name__)


def cookie_header(
    name: str, token: str, max_age: int | None = None, *, path: str = "/"
) -> str:
    """Use COOKIE_SECURE=1 when serving over HTTPS."""
    cookie = f"{name}={token}; HttpOnly; Path={path}; SameSite=Strict"
    if max_age is not None:
        cookie += f"; Max-Age={max_age}"
    if os.getenv("COOKIE_SECURE") == "1":
        cookie += "; Secure"
    return cookie


def get_session_timeout() -> int:
    try:
        return int(
            os.getenv("SESSION_TIMEOUT_MINUTES", str(DEFAULT_SESSION_TIMEOUT_MINUTES))
        )
    except ValueError:
        logger.warning(
            "Invalid SESSION_TIMEOUT_MINUTES configuration: using default=%s",
            DEFAULT_SESSION_TIMEOUT_MINUTES,
        )
        return DEFAULT_SESSION_TIMEOUT_MINUTES


def create_session(user_id: int) -> str:
    """Generate a token, persist its hash through Session, and return the token."""
    timeout = get_session_timeout()
    raw_token, token_hash = generate_token()

    Session.create(
        user_id=user_id,
        session_token_hash=token_hash,
        expires_at=(datetime.now(timezone.utc) + timedelta(minutes=timeout)).replace(
            tzinfo=None
        ),
    )
    return raw_token


def get_session(token: str | None) -> dict[str, Any] | None:
    """Validate a session token and return user details if active and unexpired."""
    return _lookup_session(token, setup_required=False)


def get_setup_session(token: str | None) -> dict[str, Any] | None:
    """Resolve only an Approved account that still needs password setup."""
    return _lookup_session(token, setup_required=True)


def _lookup_session(
    token: str | None, *, setup_required: bool
) -> dict[str, Any] | None:
    if not token or not token.strip():
        return None

    token_hash = hash_token(token.strip())
    return Session.get_by_token_hash(token_hash, setup_required=setup_required)


def revoke_session(token: str | None) -> bool:
    """Revoke a single session token."""
    if not token or not token.strip():
        return False
    token_hash = hash_token(token.strip())
    return Session.revoke(session_token_hash=token_hash) > 0
