"""Typed mappings of the existing MySQL schema; no schema changes on startup."""

from __future__ import annotations

from http import HTTPStatus
from typing import ClassVar, Self

from pydantic import ValidationError, field_validator
from sqlalchemy.exc import IntegrityError
from sqlmodel import (
    CHAR,
    Field,
    SQLModel,
    col,
    delete,
    select,
    update,
)

from models.dbservice import DBService
from models.geographic.errors import (
    GeographyValidationError,
    field_errors,
    geography_error,
)
from services.security.submissionValidation import GeographyName


class StateBase(SQLModel):
    """Validate supplied fields for a state."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
    }

    state_code: str = Field(default=None, min_length=2, max_length=2)
    state_name: GeographyName = Field(default=None, min_length=1, max_length=255)

    @field_validator("state_code", mode="before")
    @classmethod
    def check_state_code(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        code = value.strip()
        if len(code) != 2 or not code.isascii() or not code.isalpha():
            raise ValueError("Enter a two-letter state code, like IA")
        return code.upper()


class State(SQLModel, table=True):
    """State table with validated keyword creation and partial updates."""

    __tablename__: ClassVar[str] = "state"
    state_id: int = Field(default=None, primary_key=True)
    state_code: str = Field(sa_type=CHAR(2), nullable=False, unique=True)
    state_name: str = Field(max_length=255, nullable=False, unique=True)

    @classmethod
    def get_by_code(cls, state_code: str) -> Self | None:
        return DBService.execute(
            select(cls).where(col(cls.state_code) == state_code)
        ).first()

    @classmethod
    def get_by_name(cls, state_name: str) -> Self | None:
        return DBService.execute(
            select(cls).where(col(cls.state_name) == state_name)
        ).first()

    @classmethod
    def get_by_id(cls, identifier: int) -> Self | None:
        """Return the state with this primary key, or None if absent."""
        return DBService.execute(
            select(cls).where(col(cls.state_id) == identifier)
        ).first()

    @classmethod
    def get_all(cls, *conditions: object) -> list[Self]:
        """Return matching state rows ordered by name and primary key."""
        return list(
            DBService.execute(
                select(cls)
                .where(*conditions)  # type: ignore[arg-type]
                .order_by(col(cls.state_name), col(cls.state_id))
            ).all()
        )

    @classmethod
    def create(cls, *, actor_user_id: int, **values: object) -> Self:
        """Validate StateBase fields and insert a state with its audit.

        actor_user_id identifies an existing signed-in account. The insert and
        audit share a transaction; a failed audit rolls back the insert.

        Returns the stored state. Raises ValueError for invalid input and
        GeographyValidationError for recognized database constraint violations.
        """
        missing = {
            field: "Field required"
            for field in ("state_code", "state_name")
            if field not in values
        }
        if missing:
            raise ValueError(missing)
        try:
            submitted = StateBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        record = cls(**submitted.model_dump())
        try:
            with DBService.transaction():
                DBService.execute(record)
                record.audit(
                    actor_user_id, "geography_created", record.creation_summary()
                )
        except IntegrityError as error:
            geography_error(error, "state")
        return record

    def update(self, *, actor_user_id: int, **values: object) -> bool:
        """Validate supplied StateBase fields and audit stored changes.

        Omitted fields remain unchanged; parent moves are rejected by the input
        schema. Locks the stored row while comparing and saving changes, and only
        updates this instance after the transaction succeeds.

        Returns True when a value changed. Raises ValueError for invalid input or
        identity, and GeographyValidationError for a missing row or recognized
        database constraint violation.
        """
        if self.state_id is None or self.state_id <= 0:
            raise ValueError("An existing state is required")
        try:
            submitted = StateBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        supplied = submitted.model_dump(exclude_unset=True)
        if not supplied:
            return False
        try:
            with DBService.transaction():
                previous = DBService.execute(
                    select(type(self))
                    .where(col(type(self).state_id) == self.state_id)
                    .with_for_update()
                ).first()
                if previous is None:
                    raise GeographyValidationError(
                        {"save": "This state no longer exists"},
                        HTTPStatus.NOT_FOUND,
                    )
                changes = {
                    name: value
                    for name, value in supplied.items()
                    if getattr(previous, name) != value
                }
                if not changes:
                    return False
                labels = {"state_name": "name", "state_code": "code"}
                summary = "; ".join(
                    f"{labels.get(name, name)}: {getattr(previous, name)} -> {value}"
                    for name, value in changes.items()
                )
                DBService.execute(
                    update(type(self))
                    .where(col(type(self).state_id) == self.state_id)
                    .values(**changes)
                    .execution_options(synchronize_session=False)
                )
                self.audit(actor_user_id, "geography_updated", summary)
        except IntegrityError as error:
            geography_error(error, "state", updating=True)
        self.sqlmodel_update(supplied)
        return True

    def remove(self, *, actor_user_id: int) -> str:
        """Delete this state and append its audit event atomically.

        Returns the deleted name. Locks the stored row; database foreign keys
        prevent deleting referenced rows. Raises ValueError for invalid identity
        and GeographyValidationError for a missing row or dependency conflict.
        """
        if self.state_id is None or self.state_id <= 0:
            raise ValueError("An existing state is required")
        try:
            with DBService.transaction():
                previous = DBService.execute(
                    select(type(self))
                    .where(col(type(self).state_id) == self.state_id)
                    .with_for_update()
                ).first()
                if previous is None:
                    raise GeographyValidationError(
                        {"save": "This state no longer exists"},
                        HTTPStatus.NOT_FOUND,
                    )
                name = previous.state_name
                summary = previous.creation_summary()
                DBService.execute(
                    delete(type(self)).where(col(type(self).state_id) == self.state_id)
                )
                previous.audit(actor_user_id, "geography_deleted", summary)
        except IntegrityError as error:
            geography_error(error, "state", deleting=True)
        return name

    def creation_summary(self) -> str:
        """Return the parent/code and name used in creation/deletion audit text."""
        return f"code={self.state_code}; name={self.state_name}"

    def audit(self, actor_user_id: int, action: str, summary: str) -> None:
        """Append a state event through the shared geography audit functions."""
        from models.auditing.geo_audit import record_model_geography

        record_model_geography(self, actor_user_id, action, self.state_id, summary)
