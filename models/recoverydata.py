"""Cookie-bound password recovery. Recovery sessions never authorize app access."""

import hmac
from datetime import datetime
from typing import Any

from models.dbservice import DBService
from services.security.hashing import generate_token, hash_token
from services.security.submissionValidation import valid_code

_MAX_ATTEMPTS = 5


class RecoveryDBConnector:
    @staticmethod
    def create(user_id: int, code_hash: str, expires_at: datetime) -> str:
        token, token_hash = generate_token()
        DBService.execute(
            "INSERT INTO password_reset (user_id, code_hash, session_token_hash, expires_at) "
            "VALUES (%s, %s, %s, %s)",
            (user_id, code_hash, token_hash, expires_at.replace(tzinfo=None)),
        )
        return token

    @staticmethod
    def get_by_token(token: str | None, *, verified: bool = False) -> dict[str, Any]:
        if not token:
            raise ValueError("Recovery cookie required")
        record = DBService.get_row(
            "SELECT reset_id, user_id, code_hash, verified_at FROM password_reset "
            "WHERE session_token_hash = %s AND used_at IS NULL "
            "AND expires_at > UTC_TIMESTAMP() AND attempts < %s",
            (hash_token(token), _MAX_ATTEMPTS),
        )
        if record is None or (verified and record["verified_at"] is None):
            raise ValueError("Recovery session is invalid, expired, or unverified")
        return record

    @staticmethod
    def validate_recovery_code(token: str | None, code: str) -> None:
        """Verify a code, retaining failed-attempt counts."""
        record = RecoveryDBConnector.get_by_token(token)
        matches = valid_code(code) and hmac.compare_digest(
            record["code_hash"], hash_token(code)
        )
        changed = RecoveryDBConnector.update(record["reset_id"], verified=matches)
        if not matches:
            raise ValueError("Invalid recovery code")
        if changed != 1:
            RecoveryDBConnector.get_by_token(token, verified=True)

    @staticmethod
    def update(reset_id: int, *, verified: bool) -> int:
        """Save code verification or increment the failed-attempt count."""
        return DBService.execute(
            "UPDATE password_reset SET verified_at = IF(%s, UTC_TIMESTAMP(), NULL), "
            "attempts = attempts + %s WHERE reset_id = %s AND used_at IS NULL "
            "AND expires_at > UTC_TIMESTAMP() AND attempts < %s",
            (verified, int(not verified), reset_id, _MAX_ATTEMPTS),
        )

    @staticmethod
    def consume_for_user(user_id: int) -> None:
        DBService.execute(
            "UPDATE password_reset SET used_at = UTC_TIMESTAMP() WHERE user_id = %s AND used_at IS NULL",
            (user_id,),
        )
