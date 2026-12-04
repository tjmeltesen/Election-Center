"""Typed mappings of the existing MySQL schema; no schema changes on startup."""

from __future__ import annotations

import hmac
from typing import Any, ClassVar, Self

from pydantic import ValidationError, NaiveDatetime, field_validator
from sqlalchemy.dialects.mysql import SMALLINT
from sqlmodel import (
    CHAR,
    Field,
    ForeignKeyConstraint,
    Index,
    SQLModel,
    col,
    func,
    select,
    update,
)

from models.dbservice import DBService
from services.security.submissionValidation import field_errors
from models.users.session import SessionBase
from services.security import submissionValidation as validation
from services.security.hashing import hash_token
from services.security.submissionValidation import valid_code

_MAX_ATTEMPTS = 5


class RecoveryBase(SessionBase):
    """Validate recovery credentials and mutable recovery state."""

    code_hash: str = Field(
        default=None, repr=False, exclude=True, min_length=64, max_length=64
    )
    verified_at: NaiveDatetime | None = None
    used_at: NaiveDatetime | None = None
    attempts: int = Field(default=0, ge=0, le=65535)

    @field_validator("code_hash")
    @classmethod
    def check_code_hash(cls, value: str) -> str:
        if not validation.valid_token_hash(value):
            raise ValueError("Code hash must contain 64 hexadecimal characters")
        return value


class Recovery(SQLModel, table=True):
    __tablename__: ClassVar[str] = "password_reset"
    __table_args__ = (
        Index("user_id", "user_id"),
        ForeignKeyConstraint(
            ["user_id"], ["account.user_id"], ondelete="CASCADE", onupdate="CASCADE"
        ),
    )
    reset_id: int = Field(default=None, primary_key=True)
    user_id: int = Field(nullable=False)
    code_hash: str = Field(repr=False, exclude=True, sa_type=CHAR(64), nullable=False)
    session_token_hash: str = Field(
        repr=False, exclude=True, sa_type=CHAR(64), nullable=False, unique=True
    )
    verified_at: NaiveDatetime | None = Field(default=None)
    expires_at: NaiveDatetime = Field(nullable=False)
    attempts: int = Field(
        default=0,
        sa_type=SMALLINT(unsigned=True),
        nullable=False,
        sa_column_kwargs={"server_default": "0"},
    )
    used_at: NaiveDatetime | None = Field(default=None)
    created_at: NaiveDatetime = Field(
        default=None,
        nullable=False,
        sa_column_kwargs={"server_default": func.current_timestamp()},
    )

    @classmethod
    def create(cls, **values: object) -> Self:
        """Validate and insert a password-reset session.

        Args:
            **values: RecoveryBase fields: positive user_id, code_hash,
                session_token_hash, and expires_at as a naive UTC datetime.
                Callers generate the raw token and both hashes before calling.

        Returns:
            The persisted recovery record, including its generated reset_id.

        Raises:
            ValueError: Submitted fields are invalid; contains field error
                messages without submitted hashes.
        """
        errors = {
            field: "Field required"
            for field in ("user_id", "session_token_hash", "code_hash", "expires_at")
            if field not in values
        }
        if errors:
            raise ValueError(errors)
        errors = {
            field: "Extra inputs are not permitted"
            for field in ("verified_at", "used_at", "attempts", "revoked_at")
            if field in values
        }
        if errors:
            raise ValueError(errors)
        try:
            submitted = RecoveryBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        record = cls(
            code_hash=submitted.code_hash,
            session_token_hash=submitted.session_token_hash,
            **submitted.model_dump(exclude_unset=True),
        )
        DBService.execute(record)
        return record

    def update(self, **values: object) -> None:
        """Validate and save supplied state fields for this recovery record.

        Args:
            **values: RecoveryBase fields: expires_at, verified_at, used_at,
                and attempts. Omitted fields remain unchanged; explicit None
                clears verified_at or used_at. Datetimes must be naive UTC.

        Raises:
            ValueError: No positive reset_id exists, submitted fields are invalid,
                or the stored recovery record no longer exists.

        Code verification must use validate_recovery_code so attempt limits and
        conditional writes remain enforced.
        """
        if self.reset_id is None or self.reset_id <= 0:
            raise ValueError("An existing recovery session is required")
        errors = {
            field: "Extra inputs are not permitted"
            for field in ("user_id", "session_token_hash", "code_hash", "revoked_at")
            if field in values
        }
        if errors:
            raise ValueError(errors)
        try:
            submitted = RecoveryBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        changes = submitted.model_dump(exclude_unset=True)
        if not changes:
            return
        result = DBService.execute(
            update(type(self))
            .where(col(type(self).reset_id) == self.reset_id)
            .values(**changes)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount == 0:
            raise ValueError("Recovery session does not exist")
        self.sqlmodel_update(changes)

    @classmethod
    def get_by_token(
        cls, token: str | None, *, verified: bool = False
    ) -> dict[str, Any]:
        """Resolve a usable recovery session from its raw token.

        Args:
            token: Raw recovery cookie token; hashed before querying storage.
            verified: Require successful code verification when True.

        Returns:
            Internal reset_id, user_id, code_hash, and verified_at values.
            The code hash is for internal comparison and must not be exposed.

        Raises:
            ValueError: The token is missing, unknown, expired, consumed, over
                the attempt limit, or unverified when verification is required.
        """
        if not token:
            raise ValueError("Recovery cookie required")
        record = DBService.execute(
            select(Recovery).where(
                col(Recovery.session_token_hash) == hash_token(token),
                col(Recovery.used_at).is_(None),
                col(Recovery.expires_at) > func.utc_timestamp(),
                col(Recovery.attempts) < _MAX_ATTEMPTS,
            )
        ).first()
        if record is None or (verified and record.verified_at is None):
            raise ValueError("Recovery session is invalid, expired, or unverified")
        return {
            "reset_id": record.reset_id,
            "user_id": record.user_id,
            "code_hash": record.code_hash,
            "verified_at": record.verified_at,
        }

    @classmethod
    def validate_recovery_code(cls, token: str | None, code: str) -> None:
        """Check a code and atomically record verification or a failed attempt.

        Args:
            token: Raw recovery cookie token.
            code: Submitted six-digit recovery code.

        Raises:
            ValueError: The recovery session is unusable or the code is invalid.
        """
        record = cls.get_by_token(token)
        matches = valid_code(code) and hmac.compare_digest(
            record["code_hash"], hash_token(code)
        )
        changed = cls._record_code_attempt(record["reset_id"], verified=matches)
        if not matches:
            raise ValueError("Invalid recovery code")
        if changed != 1:
            cls.get_by_token(token, verified=True)

    @classmethod
    def _record_code_attempt(cls, reset_id: int, *, verified: bool) -> int:
        """Record a code result only while the recovery session remains usable.

        A successful result sets verified_at; failure clears it and increments
        attempts in SQL. Returns the number of rows changed. DBService provides
        the transaction for this single conditional statement.
        """
        result = DBService.execute(
            update(cls)
            .where(
                col(cls.reset_id) == reset_id,
                col(cls.used_at).is_(None),
                col(cls.expires_at) > func.utc_timestamp(),
                col(cls.attempts) < _MAX_ATTEMPTS,
            )
            .values(
                verified_at=func.utc_timestamp() if verified else None,
                attempts=cls.attempts + int(not verified),
            )
            .execution_options(synchronize_session=False)
        )
        return result.rowcount

    @classmethod
    def consume_for_user(cls, user_id: int) -> None:
        """Mark all unconsumed recovery sessions for an account as used.

        Args:
            user_id: Identifier of the account whose recovery sessions should
                be consumed, typically after a successful password reset.
        """
        DBService.execute(
            update(cls)
            .where(col(Recovery.user_id) == user_id, col(Recovery.used_at).is_(None))
            .values(used_at=func.utc_timestamp())
            .execution_options(synchronize_session=False)
        )
