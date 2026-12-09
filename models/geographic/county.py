"""Typed mappings of the existing MySQL schema; no schema changes on startup."""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING, ClassVar, Self

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlmodel import (
    Field,
    ForeignKeyConstraint,
    Index,
    Relationship,
    SQLModel,
    UniqueConstraint,
    col,
    delete,
    select,
    update,
)

from models.dbservice import DBService
from models.geographic.dependencies import require_unused_for_parent_change
from models.geographic.errors import (
    GeographyValidationError,
    field_errors,
    geography_error,
)
from services.security.submissionValidation import GeographyName

if TYPE_CHECKING:
    from models.geographic.state import State


class CountyBase(SQLModel):
    """Validate supplied fields for a county."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
    }

    state_id: int = Field(default=None, gt=0, le=2147483647)
    county_name: GeographyName = Field(default=None, min_length=1, max_length=255)


class County(SQLModel, table=True):
    """County table with validated names and unused-only parent changes."""

    __tablename__: ClassVar[str] = "county"
    __table_args__ = (
        Index("state_id", "state_id"),
        ForeignKeyConstraint(
            ["state_id"], ["state.state_id"], ondelete="RESTRICT", onupdate="CASCADE"
        ),
        UniqueConstraint("state_id", "county_name"),
    )
    county_id: int = Field(default=None, primary_key=True)
    state_id: int = Field(nullable=False)
    county_name: str = Field(max_length=255, nullable=False)

    state: State = Relationship()

    @classmethod
    def get_by_state(cls, state_id: int) -> list[Self]:
        return cls.get_all(col(cls.state_id) == state_id)

    @classmethod
    def get_by_name(cls, state_id: int, county_name: str) -> Self | None:
        return DBService.execute(
            select(cls).where(
                col(cls.state_id) == state_id, col(cls.county_name) == county_name
            )
        ).first()

    @classmethod
    def get_by_id(cls, identifier: int) -> Self | None:
        """Return the county with this primary key, or None if absent."""
        return DBService.execute(
            select(cls).where(col(cls.county_id) == identifier)
        ).first()

    @classmethod
    def get_all(cls, *conditions: object) -> list[Self]:
        """Return matching county rows ordered by name and primary key."""
        return list(
            DBService.execute(
                select(cls)
                .where(*conditions)  # type: ignore[arg-type]
                .order_by(col(cls.county_name), col(cls.county_id))
            ).all()
        )

    @classmethod
    def create(cls, *, actor_user_id: int, **values: object) -> Self:
        """Validate CountyBase fields and insert a county with its audit.

        actor_user_id identifies an existing signed-in account. The insert and
        audit share a transaction; a failed audit rolls back the insert.

        Returns the stored county. Raises ValueError for invalid input and
        GeographyValidationError for recognized database constraint violations.
        """
        missing = {
            field: "Field required"
            for field in ("state_id", "county_name")
            if field not in values
        }
        if missing:
            raise ValueError(missing)
        try:
            submitted = CountyBase.model_validate(values)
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
            geography_error(error, "county")
        return record

    def update(self, *, actor_user_id: int, **values: object) -> bool:
        """Validate supplied CountyBase fields and audit stored changes.

        Omitted fields remain unchanged; parent moves require an unused row.
        Locks the stored row while comparing and saving changes, and only
        updates this instance after the transaction succeeds.

        Returns True when a value changed. Raises ValueError for invalid input or
        identity, and GeographyValidationError for a missing row or recognized
        database constraint violation.
        """
        if self.county_id is None or self.county_id <= 0:
            raise ValueError("An existing county is required")
        try:
            submitted = CountyBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        supplied = submitted.model_dump(exclude_unset=True)
        if not supplied:
            return False
        try:
            with DBService.transaction():
                previous = DBService.execute(
                    select(type(self))
                    .where(col(type(self).county_id) == self.county_id)
                    .with_for_update()
                ).first()
                if previous is None:
                    raise GeographyValidationError(
                        {"save": "This county no longer exists"},
                        HTTPStatus.NOT_FOUND,
                    )
                changes = {
                    name: value
                    for name, value in supplied.items()
                    if getattr(previous, name) != value
                }
                if not changes:
                    return False
                if "state_id" in changes:
                    require_unused_for_parent_change("county", self.county_id)
                labels = {"county_name": "name", "state_id": "state"}
                summary = "; ".join(
                    f"{labels.get(name, name)}: {getattr(previous, name)} -> {value}"
                    for name, value in changes.items()
                )
                DBService.execute(
                    update(type(self))
                    .where(col(type(self).county_id) == self.county_id)
                    .values(**changes)
                    .execution_options(synchronize_session=False)
                )
                self.audit(actor_user_id, "geography_updated", summary)
        except IntegrityError as error:
            geography_error(error, "county", updating=True)
        self.sqlmodel_update(supplied)
        return True

    def remove(self, *, actor_user_id: int) -> str:
        """Delete this county and append its audit event atomically.

        Returns the deleted name. Locks the stored row; database foreign keys
        prevent deleting referenced rows. Raises ValueError for invalid identity
        and GeographyValidationError for a missing row or dependency conflict.
        """
        if self.county_id is None or self.county_id <= 0:
            raise ValueError("An existing county is required")
        try:
            with DBService.transaction():
                previous = DBService.execute(
                    select(type(self))
                    .where(col(type(self).county_id) == self.county_id)
                    .with_for_update()
                ).first()
                if previous is None:
                    raise GeographyValidationError(
                        {"save": "This county no longer exists"},
                        HTTPStatus.NOT_FOUND,
                    )
                name = previous.county_name
                summary = previous.creation_summary()
                DBService.execute(
                    delete(type(self)).where(
                        col(type(self).county_id) == self.county_id
                    )
                )
                previous.audit(actor_user_id, "geography_deleted", summary)
        except IntegrityError as error:
            geography_error(error, "county", deleting=True)
        return name

    def creation_summary(self) -> str:
        """Return the parent/code and name used in creation/deletion audit text."""
        return f"state_id={self.state_id}; name={self.county_name}"

    def audit(self, actor_user_id: int, action: str, summary: str) -> None:
        """Append a county event through the shared geography audit functions."""
        from models.auditing.geo_audit import record_model_geography

        record_model_geography(self, actor_user_id, action, self.county_id, summary)
