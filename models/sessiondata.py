"""Session records through the shared DBService."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from models.dbservice import DBService

_SELECT_ACTIVE_SESSION = (
    "SELECT s.session_id, s.user_id, s.expires_at, s.created_at, "
    "a.role_id, r.role_name, a.account_status, a.must_change_password, "
    "ur.email, ur.name, ur.phone "
    "FROM session AS s "
    "JOIN account AS a ON a.user_id = s.user_id "
    "JOIN role AS r ON r.role_id = a.role_id "
    "LEFT JOIN user_record AS ur ON ur.user_id = a.user_id "
    "WHERE s.session_token_hash = %s AND s.revoked_at IS NULL "
    "AND s.expires_at > UTC_TIMESTAMP() AND a.account_status = 'Approved' "
    "AND a.must_change_password = %s"
)


@dataclass
class SessionData:
    """A session hash or account identifies the sessions to revoke on update."""

    user_id: int | None = None
    session_token_hash: str | None = field(default=None, repr=False)

    @staticmethod
    def create(
        user_id: int, session_token_hash: str, timeout_minutes: int
    ) -> SessionData:
        """Save a hashed session token; callers retain the raw token."""
        DBService.execute(
            "INSERT INTO session (session_token_hash, user_id, expires_at) "
            "VALUES (%s, %s, UTC_TIMESTAMP() + INTERVAL %s MINUTE)",
            (session_token_hash, user_id, timeout_minutes),
        )
        return SessionData(user_id=user_id, session_token_hash=session_token_hash)

    def update(self) -> int:
        """Revoke one token, or all tokens for an account; return the row count."""
        if self.session_token_hash is not None:
            column = "session_token_hash"
            identifier: str | int = self.session_token_hash
        elif self.user_id is not None:
            column = "user_id"
            identifier = self.user_id
        else:
            raise ValueError("A session hash or account is required")
        return DBService.execute(
            "UPDATE session SET revoked_at = UTC_TIMESTAMP() "
            f"WHERE {column} = %s AND revoked_at IS NULL",
            (identifier,),
        )

    @staticmethod
    def get_by_token_hash(
        session_token_hash: str, *, setup_required: bool = False
    ) -> dict[str, Any] | None:
        """Read an active session with current account permissions and user details."""
        return DBService.get_row(
            _SELECT_ACTIVE_SESSION, (session_token_hash, setup_required)
        )
