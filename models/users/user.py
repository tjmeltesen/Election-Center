"""Typed mappings of the existing MySQL schema; no schema changes on startup."""

from __future__ import annotations


from datetime import UTC, date, datetime
from typing import ClassVar, Self, TYPE_CHECKING


from pydantic import ValidationError, field_validator
from sqlmodel import (
    Field,
    ForeignKeyConstraint,
    Index,
    Relationship,
    SQLModel,
    col,
    select,
    update,
)

from models.dbservice import DBService
from services.security.submissionValidation import field_errors
from services.security import hashing, submissionValidation as validation
from services.security.submissionValidation import (
    normalize_email,
    normalize_phone,
)

if TYPE_CHECKING:
    from models.users.account import Account


class UserBase(SQLModel):
    """Validate supplied personal details and trusted create-only credentials."""

    model_config = {"extra": "forbid", "hide_input_in_errors": True}

    user_id: int = Field(default=None, gt=0)
    email: str = Field(default=None, max_length=255)
    password_hash: str = Field(
        default=None, repr=False, exclude=True, min_length=1, max_length=255
    )
    name: str = Field(default="", max_length=255)
    phone: str | None = None
    carrier: str = Field(default="Other", max_length=100)
    dob: date | None = None

    @field_validator("email")
    @classmethod
    def check_email(cls, value: str) -> str:
        email = validation.normalize_email(value)
        if not validation.valid_email(email):
            raise ValueError("Enter a valid email address")
        return email

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        return validation.normalize_name(value)

    @field_validator("phone")
    @classmethod
    def check_phone(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if not validation.valid_phone_text(value):
            raise ValueError("Enter a 10-digit phone number")
        return validation.normalize_phone(value)

    @field_validator("carrier", mode="before")
    @classmethod
    def check_carrier(cls, value: object) -> object:
        if value is None:
            return "Other"
        return (value.strip() or "Other") if isinstance(value, str) else value

    @field_validator("dob", mode="before")
    @classmethod
    def normalize_dob(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("dob")
    @classmethod
    def check_dob(cls, value: date | None) -> date | None:
        if value is not None and value > datetime.now(UTC).date():
            raise ValueError("Date of birth cannot be in the future")
        return value


class User(SQLModel, table=True):
    __tablename__: ClassVar[str] = "user_record"
    __table_args__ = (
        Index("user_id", "user_id"),
        ForeignKeyConstraint(
            ["user_id"], ["account.user_id"], ondelete="CASCADE", onupdate="CASCADE"
        ),
        Index("ix_user_record_dob", "dob"),
    )
    record_id: int = Field(default=None, primary_key=True)
    user_id: int = Field(nullable=False, unique=True)
    email: str = Field(max_length=255, nullable=False, unique=True)
    phone: str | None = Field(default=None, max_length=50, unique=True)
    carrier: str = Field(max_length=100, nullable=False)
    password_hash: str = Field(repr=False, exclude=True, max_length=255, nullable=False)
    name: str = Field(max_length=255, nullable=False)
    dob: date | None = Field(default=None)
    accounts: Account = Relationship(back_populates="user")

    @classmethod
    def get_by_id(cls, user_id: int) -> Self | None:
        """Return the personal record for an account, or None if absent.

        Args:
            user_id: Owning account identifier, not the personal record_id.
        """
        return DBService.execute(select(cls).where(col(cls.user_id) == user_id)).first()

    @classmethod
    def get_by_email(cls, email: str) -> Self | None:
        """Return a user by trimmed, lowercase email, or None if absent."""
        return DBService.execute(
            select(cls).where(col(cls.email) == normalize_email(email))
        ).first()

    @classmethod
    def get_by_phone(cls, phone: str) -> Self | None:
        """Return a user by normalized phone digits, or None if absent.

        Formatting is removed before lookup. Input containing no digits returns
        None without querying the database.
        """
        digits = normalize_phone(phone)
        if not digits:
            return None
        return DBService.execute(select(cls).where(col(cls.phone) == digits)).first()

    @staticmethod
    def hash_for_storage(password: str) -> str:
        """Hash a raw password using the shared password-storage implementation."""
        return hashing.hash_password(password)

    def password_matches(self, password: str) -> bool:
        """Return whether a raw password matches this user's stored hash."""
        return hashing.verify_password(password, self.password_hash)

    @classmethod
    def create(cls, **values: object) -> Self:
        """Validate personal fields and insert a record for an existing account.

        Args:
            **values: UserBase fields: required user_id, email, and server-made
                password_hash; optional name, phone, carrier, and dob.

        Returns:
            The persisted user record, including its generated record_id.

        Raises:
            ValueError: Submitted fields fail validation; contains sanitized
                field error messages. Database constraints enforce account
                existence and email, phone, and account uniqueness.
        """
        errors = {
            field: "Field required"
            for field in ("user_id", "password_hash", "email")
            if field not in values
        }
        if errors:
            raise ValueError(errors)
        try:
            submitted = UserBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        record = cls(
            password_hash=submitted.password_hash,
            **submitted.model_dump(),
        )
        DBService.execute(record)
        return record

    def update(self, **values: object) -> None:
        """Validate and save supplied personal fields for this account.

        Args:
            **values: UserBase fields: email, name, phone, carrier, and dob.
                Omitted fields are preserved; phone and dob can be cleared.

        Raises:
            ValueError: This instance has no positive user_id, submitted fields
                are invalid, or the stored personal record no longer exists.
            IntegrityError: An email or phone conflicts with a database constraint.
        """
        if not self.user_id or self.user_id <= 0:
            raise ValueError("An existing account is required")
        errors = {
            field: "Extra inputs are not permitted"
            for field in ("user_id", "password_hash")
            if field in values
        }
        if errors:
            raise ValueError(errors)
        try:
            submitted = UserBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        if "name" in submitted.model_fields_set and not validation.valid_name(
            submitted.name
        ):
            raise ValueError({"name": "Name is required"})
        values = submitted.model_dump(exclude_unset=True)
        if not values:
            return
        with DBService.transaction():
            if type(self).get_by_id(self.user_id) is None:
                raise ValueError("User record does not exist")
            DBService.execute(
                update(type(self))
                .where(col(type(self).user_id) == self.user_id)
                .values(**values)
            )
        self.sqlmodel_update(values)

    def set_password(self, new_password: str) -> None:
        """Hash and persist a raw password for this user's email.

        Password policy, authorization, and session revocation must be handled
        by the calling password-change workflow.
        """
        self.password_hash = self.hash_for_storage(new_password)
        DBService.execute(
            update(type(self))
            .where(col(type(self).email) == self.email)
            .values(password_hash=self.password_hash)
        )

    @classmethod
    def save_password_hash(cls, user_id: int, password_hash: str) -> None:
        """Persist an already-generated password hash for an account.

        Args:
            user_id: Owning account identifier.
            password_hash: Hash generated by the shared password-storage helper.

        Authorization, password policy, and session revocation belong to the
        calling workflow. This method performs only the database write.
        """
        DBService.execute(
            update(cls)
            .where(col(cls.user_id) == user_id)
            .values(password_hash=password_hash)
        )
