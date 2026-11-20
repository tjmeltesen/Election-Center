"""Session management service.

Handles secure session creation, validation, and revocation using the `session` table.
"""

import os
from typing import Any

from models.sessiondata import SessionData
from services.security.hashing import generate_token, hash_token
from services.logger import get_logger

DEFAULT_SESSION_TIMEOUT_MINUTES = 30
logger = get_logger(__name__)


def cookie_header(name: str, token: str, max_age: int | None = None) -> str:
    """Use COOKIE_SECURE=1 when serving over HTTPS."""
    cookie = f"{name}={token}; HttpOnly; Path=/; SameSite=Strict"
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
    """Create a new session for user_id using hashing.generate_token and return the raw session token."""
    timeout = get_session_timeout()
    raw_token, token_hash = generate_token()

    SessionData.create(user_id, token_hash, timeout)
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
    return SessionData.get_by_token_hash(token_hash, setup_required=setup_required)


def revoke_session(token: str | None) -> bool:
    """Revoke a single session token."""
    if not token or not token.strip():
        return False
    token_hash = hash_token(token.strip())
    return SessionData(session_token_hash=token_hash).update() > 0


def revoke_user_sessions(user_id: int) -> None:
    """Revoke all ordinary and setup sessions through DBService."""
    SessionData(user_id=user_id).update()
