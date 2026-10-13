from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
import hmac

from models.dbservice import DBService
from services.security.hashing import hash_password, hash_token
from services.security.submissionValidation import valid_identifier, valid_code

_MAX_ATTEMPTS = 5
_COLUMNS = (
    "pr.reset_id, pr.username, pr.code_hash, pr.expires_at, "
    "pr.attempts, pr.used_at, pr.created_at"
)
_EXPIRATION_TIME = timedelta(minutes=10)


def _utc(value: datetime) -> datetime:
    """MySQL stores naive UTC dates; convert to inputs in the same timezone."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _identifier(identifier: str) -> tuple[str, str]:
    identifier = identifier.strip()
    if not valid_identifier(identifier):
        raise ValueError("Invalid recovery identifier")
    if "@" in identifier:
        return identifier.lower(), "email"
    return identifier, "phone"


@dataclass
class RecoveryData:
    """Recovery record. Dates supplied by the connector are UTC."""
    username: str
    code_hash: str
    expires_at: datetime
    reset_id: int | None = None
    attempts: int = 0
    used_at: datetime | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def validate(self) -> bool:
        return self.expires_at > datetime.now(timezone.utc)


class RecoveryDBConnector:
    @staticmethod
    def _from_row(row: dict | None) -> RecoveryData | None:
        if row is None:
            return None
        values = dict(row)
        for name in ("expires_at", "created_at", "used_at"):
            if values.get(name) is not None:
                values[name] = _utc(values[name])
        return RecoveryData(**values)

    @staticmethod
    def create(
        identifier: str,
        code_hash: str,
        expires_at: datetime | None = None,
        attempts: int = 0,
        created_at: datetime | None = None,
        *,
        used_at: datetime | None = None,
    ) -> bool:
        """Resolve an email/phone to an account and persist a new recovery record."""
        identifier, account_field = _identifier(identifier)
        user = DBService.get_row(f"SELECT username FROM users WHERE {account_field} = %s", (identifier,))
        if user is None:
            return False
        now = datetime.now(timezone.utc)
        expires_at = _utc(expires_at) if expires_at is not None else now + _EXPIRATION_TIME
        created_at = _utc(created_at) if created_at is not None else now
        if expires_at <= now or used_at is not None:
            return False

        # MySQL DATETIME stores UTC without timezone information.
        changed = DBService.execute(
            "INSERT INTO password_reset "
            "(username, code_hash, expires_at, attempts, used_at, created_at) "
            "VALUES (%s, %s, %s, %s, NULL, %s)",
            (user["username"], code_hash, expires_at.replace(tzinfo=None),
             attempts, created_at.replace(tzinfo=None)),
        )
        return changed > 0

    @staticmethod
    def get_by_identifier(identifier: str) -> "RecoveryData | None":
        identifier, account_field = _identifier(identifier)
        row = DBService.get_row(
            f"SELECT {_COLUMNS} FROM password_reset AS pr "
            "JOIN users AS u ON u.username = pr.username "
            f"WHERE u.{account_field} = %s AND pr.used_at IS NULL "
            "AND pr.expires_at > UTC_TIMESTAMP(6) "
            "ORDER BY pr.created_at DESC, pr.reset_id DESC LIMIT 1",
            (identifier,),
        )
        return RecoveryDBConnector._from_row(row)

    @staticmethod
    def get_by_code_hash(code_hash: str) -> "RecoveryData | None":
        """Lookup only; a code hash alone must not authorize a password change."""
        rows = DBService.get_rows(
            f"SELECT {_COLUMNS} FROM password_reset AS pr "
            "WHERE pr.code_hash = %s AND pr.used_at IS NULL "
            "AND pr.expires_at > UTC_TIMESTAMP(6) LIMIT 2",
            (code_hash,),
        )
        # Six-digit codes can collide. Do not arbitrarily select an account.
        return RecoveryDBConnector._from_row(rows[0]) if len(rows) == 1 else None

    @staticmethod
    def update_attempts(identifier: str, attempts: int) -> bool:
        if not 0 <= attempts <= 65535:
            raise ValueError("Invalid attempt count")
        record = RecoveryDBConnector.get_by_identifier(identifier)
        if record is None:
            return False
        return DBService.execute(
            "UPDATE password_reset SET attempts = %s WHERE reset_id = %s "
            "AND used_at IS NULL AND expires_at > UTC_TIMESTAMP(6)",
            (attempts, record.reset_id),
        ) > 0

    @staticmethod
    def remove_by_identifier(identifier: str) -> bool:
        identifier, account_field = _identifier(identifier)
        return DBService.execute(
            "DELETE pr FROM password_reset AS pr "
            "JOIN users AS u ON u.username = pr.username "
            f"WHERE u.{account_field} = %s",
            (identifier,),
        ) > 0

    @staticmethod
    def clean_up_expired_records() -> bool:
        return DBService.execute(
            "DELETE FROM password_reset WHERE expires_at <= UTC_TIMESTAMP(6)"
        ) > 0

    @staticmethod
    def _validated_record(identifier: str, code: str) -> RecoveryData:
        code = code.strip()
        if not valid_code(code):
            raise ValueError("Invalid recovery code")
        record = RecoveryDBConnector.get_by_identifier(identifier)
        if record is None or record.attempts >= _MAX_ATTEMPTS:
            raise ValueError("Recovery code is invalid, expired, or exhausted")
        if not hmac.compare_digest(record.code_hash, hash_token(code)):
            # Increment in SQL so simultaneous failed guesses are not lost.
            DBService.execute(
                "UPDATE password_reset SET attempts = attempts + 1 "
                "WHERE reset_id = %s AND used_at IS NULL "
                "AND expires_at > UTC_TIMESTAMP(6) AND attempts < %s",
                (record.reset_id, _MAX_ATTEMPTS),
            )
            raise ValueError("Invalid recovery code")
        return record

    @staticmethod
    def validate_recovery_code(identifier: str, code: str) -> bool:
        """Confirm an account-bound code without consuming it."""
        record = RecoveryDBConnector._validated_record(identifier, code)
        # Recheck the limit and expiry after validation in case they changed.
        row = DBService.get_row(
            "SELECT reset_id FROM password_reset WHERE reset_id = %s "
            "AND code_hash = %s AND used_at IS NULL "
            "AND expires_at > UTC_TIMESTAMP(6) AND attempts < %s",
            (record.reset_id, record.code_hash, _MAX_ATTEMPTS),
        )
        if row is None:
            raise ValueError("Recovery code is no longer valid")
        return True

    @staticmethod
    def new_password_submission(
        new_password: str,
        confirmed_password: str,
        identifier: str = "",
        code: str = "",
    ) -> bool:
        """Update the password and consume its code in one execute transaction."""
        if new_password != confirmed_password:
            raise ValueError("Passwords do not match")
        if len(new_password) < 7:
            raise ValueError("Password must contain at least 7 characters")
        identifier, account_field = _identifier(identifier)
        record = RecoveryDBConnector._validated_record(identifier, code)
        password_hash = hash_password(new_password)
        changed = DBService.execute(
            "UPDATE users AS u "
            "JOIN password_reset AS pr ON pr.username = u.username "
            "SET u.password_hash = %s, pr.used_at = UTC_TIMESTAMP(6) "
            "WHERE pr.reset_id = %s AND u.username = %s "
            f"AND u.{account_field} = %s AND pr.code_hash = %s "
            "AND pr.used_at IS NULL AND pr.expires_at > UTC_TIMESTAMP(6) "
            "AND pr.attempts < %s",
            (password_hash, record.reset_id, record.username, identifier,
             record.code_hash, _MAX_ATTEMPTS),
        )
        if changed == 0:
            raise ValueError("Recovery code is no longer valid")
        return True
