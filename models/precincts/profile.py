"""Polling location and election-office contact for a precinct (UC01 step 2)."""

from __future__ import annotations

from typing import ClassVar, Self

from pydantic import ValidationError, field_validator
from sqlmodel import Field, ForeignKeyConstraint, SQLModel, col, select

from models.auditing.audit_action import AuditAction
from models.dbservice import DBService
from models.precincts.errors import PrecinctError
from models.precincts.rules import lock_precinct, require_administrator
from services.security import submissionValidation as validation
from services.security.submissionValidation import field_errors

PROFILE_FIELDS = (
    "polling_location",
    "office_name",
    "office_phone",
    "office_email",
    "office_mailing_address",
)


def _text(value: object) -> object:
    """Collapse internal whitespace and reject control characters."""
    if not isinstance(value, str):
        return value
    text = " ".join(value.split())
    if any(ord(char) < 32 or ord(char) == 127 for char in text):
        raise ValueError("Contains characters that are not allowed")
    return text


class PrecinctProfileBase(SQLModel):
    """Validate every required profile field; all five are required (UC01-FR03)."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
    }

    polling_location: str = Field(min_length=1, max_length=255)
    office_name: str = Field(min_length=1, max_length=255)
    office_phone: str = Field(min_length=10, max_length=50)
    office_email: str = Field(min_length=3, max_length=255)
    office_mailing_address: str = Field(min_length=1, max_length=255)

    @field_validator(
        "polling_location", "office_name", "office_mailing_address", mode="before"
    )
    @classmethod
    def normalize_text(cls, value: object) -> object:
        return _text(value)

    @field_validator("office_phone", mode="before")
    @classmethod
    def check_phone(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        if not validation.valid_phone_text(value.strip()):
            raise ValueError("Enter a 10-digit phone number")
        return validation.normalize_phone(value)

    @field_validator("office_email", mode="before")
    @classmethod
    def check_email(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        email = validation.normalize_email(value)
        if not validation.valid_email(email) or " " in email:
            raise ValueError("Enter a valid email address")
        return email


class PrecinctProfile(SQLModel, table=True):
    """One polling location and election-office contact per precinct."""

    __tablename__: ClassVar[str] = "precinct_profile"
    __table_args__ = (
        ForeignKeyConstraint(
            ["precinct_id"],
            ["precinct.precinct_id"],
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
    )

    precinct_id: int = Field(primary_key=True)
    polling_location: str = Field(max_length=255)
    office_name: str = Field(max_length=255)
    office_phone: str = Field(max_length=50)
    office_email: str = Field(max_length=255)
    office_mailing_address: str = Field(max_length=255)

    @classmethod
    def get_by_precinct(cls, precinct_id: int) -> Self | None:
        return DBService.execute(
            select(cls).where(col(cls.precinct_id) == precinct_id)
        ).first()

    @classmethod
    def validate_fields(cls, values: dict[str, object]) -> PrecinctProfileBase:
        """Return validated fields or raise PrecinctError naming each bad field."""
        missing = {
            field: "This field is required"
            for field in PROFILE_FIELDS
            if not str(values.get(field) or "").strip()
        }
        try:
            submitted = PrecinctProfileBase.model_validate(values)
        except ValidationError as error:
            raise PrecinctError({**field_errors(error), **missing}) from None
        if missing:
            raise PrecinctError(missing)
        return submitted

    @classmethod
    def save(cls, precinct_id: int, *, actor_user_id: int, **values: object) -> bool:
        """Create or replace a precinct's profile and audit the change.

        Returns True when a stored value changed. Validation happens before any
        write, so invalid input saves nothing (UC01-A1).
        """
        from models.auditing.precinct_audit import record_precinct_event

        submitted = cls.validate_fields(values)
        with DBService.transaction():
            require_administrator(actor_user_id)
            lock_precinct(precinct_id)
            previous = DBService.execute(
                select(cls).where(col(cls.precinct_id) == precinct_id).with_for_update()
            ).first()
            fields = submitted.model_dump()
            if previous is None:
                changed = list(PROFILE_FIELDS)
                DBService.execute(cls(precinct_id=precinct_id, **fields))
            else:
                changed = [
                    name
                    for name in PROFILE_FIELDS
                    if getattr(previous, name) != fields[name]
                ]
                if not changed:
                    return False
                previous.sqlmodel_update(fields)
                DBService.execute(previous)
            record_precinct_event(
                AuditAction.PRECINCT_PROFILE_SAVED,
                actor_user_id=actor_user_id,
                row_id=precinct_id,
                summary=("created" if previous is None else "changed")
                + ": "
                + ", ".join(changed),
            )
        return True
