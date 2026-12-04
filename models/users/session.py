"""Typed mappings of the existing MySQL schema; no schema changes on startup."""

from __future__ import annotations

from typing import Any, ClassVar, Self

from pydantic import ValidationError, NaiveDatetime, field_validator
from sqlmodel import (
    CHAR,
    Field,
    ForeignKeyConstraint,
    Index,
    Relationship,
    SQLModel,
    col,
    func,
    select,
    update,
)

from models.dbservice import DBService
from models.users.account import Account
from services.security.submissionValidation import field_errors
from services.security import submissionValidation as validation
from models.users.role import Role
from models.users.user import User


class SessionBase(SQLModel):
    """Validate session credentials and mutable timestamps."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
    }

    user_id: int = Field(default=None, gt=0)
    session_token_hash: str = Field(
        default=None, repr=False, exclude=True, min_length=64, max_length=64
    )
    expires_at: NaiveDatetime = Field(default=None)
    revoked_at: NaiveDatetime | None = None

    @field_validator("session_token_hash")
    @classmethod
    def check_token_hash(cls, value: str) -> str:
        if not validation.valid_token_hash(value):
            raise ValueError("Token hash must contain 64 hexadecimal characters")
        return value


class Session(SQLModel, table=True):
    __tablename__: ClassVar[str] = "session"
    __table_args__ = (
        Index("user_id", "user_id"),
        ForeignKeyConstraint(
            ["user_id"], ["account.user_id"], ondelete="CASCADE", onupdate="CASCADE"
        ),
    )
    session_id: int = Field(default=None, primary_key=True)
    session_token_hash: str = Field(
        repr=False, exclude=True, sa_type=CHAR(64), nullable=False, unique=True
    )
    user_id: int = Field(nullable=False)
    created_at: NaiveDatetime = Field(
        default=None,
        nullable=False,
        sa_column_kwargs={"server_default": func.current_timestamp()},
    )
    expires_at: NaiveDatetime = Field(nullable=False)
    revoked_at: NaiveDatetime | None = Field(default=None)

    account: Account = Relationship()

    @classmethod
    def create(cls, **values: object) -> Self:
        """Validate session fields and insert a new authentication session.

        Args:
            **values: SessionBase fields: positive user_id, session_token_hash,
                and expires_at as a naive UTC datetime. The hash must contain
                exactly 64 hexadecimal characters.

        Returns:
            The persisted session, including its generated session_id.

        Raises:
            ValueError: Submitted fields fail validation; the exception contains
                field error messages without submitted values.
        """
        errors = {
            field: "Field required"
            for field in ("user_id", "session_token_hash", "expires_at")
            if field not in values
        }
        if errors:
            raise ValueError(errors)
        errors = {
            field: "Extra inputs are not permitted"
            for field in ("revoked_at",)
            if field in values
        }
        if errors:
            raise ValueError(errors)
        try:
            submitted = SessionBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        record = cls(
            session_token_hash=submitted.session_token_hash,
            **submitted.model_dump(exclude_unset=True),
        )
        DBService.execute(record)
        return record

    def update(self, **values: object) -> None:
        """Validate and save supplied expiration or revocation fields.

        Uses this instance's session_id to identify the stored session. Omitted
        fields remain unchanged; revoked_at=None clears revocation. DBService
        handles the transaction for the single update statement.

        Args:
            **values: SessionBase fields: expires_at and revoked_at, expressed
                as naive UTC datetimes. Only revoked_at accepts explicit None.

        Raises:
            ValueError: The instance has no positive session_id, submitted fields
                are invalid, or the stored session no longer exists.
        """
        if self.session_id is None or self.session_id <= 0:
            raise ValueError("An existing session is required")
        errors = {
            field: "Extra inputs are not permitted"
            for field in ("user_id", "session_token_hash")
            if field in values
        }
        if errors:
            raise ValueError(errors)
        try:
            submitted = SessionBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        changes = submitted.model_dump(exclude_unset=True)
        if not changes:
            return
        result = DBService.execute(
            update(type(self))
            .where(col(type(self).session_id) == self.session_id)
            .values(**changes)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount == 0:
            raise ValueError("Session does not exist")
        self.sqlmodel_update(changes)

    @classmethod
    def revoke(
        cls, *, user_id: int | None = None, session_token_hash: str | None = None
    ) -> int:
        """Revoke active sessions by account or token hash; return rows changed.

        Exactly one selector is required. DBService handles the transaction for
        the single update statement.

        Args:
            user_id: Positive account identifier to revoke all its unrevoked
                sessions. Cannot be combined with session_token_hash.
            session_token_hash: Stored token hash identifying one session.

        Returns:
            Number of sessions marked revoked. Expired sessions are included if
            they have not already been revoked.

        Raises:
            ValueError: Neither selector is supplied, both are supplied, or the
                supplied account identifier is not positive.
        """
        if session_token_hash is not None and user_id is None:
            condition = col(cls.session_token_hash) == session_token_hash
        elif user_id is not None and user_id > 0 and session_token_hash is None:
            condition = col(cls.user_id) == user_id
        else:
            raise ValueError("A session hash or account is required")
        result = DBService.execute(
            update(cls)
            .where(condition, col(cls.revoked_at).is_(None))
            .values(revoked_at=func.utc_timestamp())
            .execution_options(synchronize_session=False)
        )
        return result.rowcount

    @classmethod
    def get_by_token_hash(
        cls, session_token_hash: str, *, setup_required: bool = False
    ) -> dict[str, Any] | None:
        """Resolve an unexpired, unrevoked session for an Approved account.

        Joins the account, role, and optional personal record. The account's
        password-change requirement must match setup_required exactly.

        Args:
            session_token_hash: Stored token hash to look up, not the raw token.
            setup_required: True selects accounts that must change their password;
                False selects accounts whose password setup is complete.

        Returns:
            A dictionary containing session_id, user_id, expires_at, created_at,
            role_id, role_name, account_status, must_change_password, email, name,
            and phone. Personal details can be None if no user record exists.
            Returns None when no session meets all eligibility checks.
        """
        query = (
            select(  # type: ignore[call-overload]
                col(Session.session_id),
                col(Session.user_id),
                col(Session.expires_at),
                col(Session.created_at),
                col(Account.role_id),
                col(Role.role_name),
                col(Account.account_status),
                col(Account.must_change_password),
                col(User.email),
                col(User.name),
                col(User.phone),
            )
            .join(Session.account)
            .join(Account.role)
            .outerjoin(Account.user)
            .where(
                col(Session.session_token_hash) == session_token_hash,
                col(Session.revoked_at).is_(None),
                col(Session.expires_at) > func.utc_timestamp(),
                col(Account.account_status) == "Approved",
                col(Account.must_change_password) == setup_required,
            )
        )
        with DBService.transaction():
            row = DBService.execute(query).first()
            return dict(row._mapping) if row else None
