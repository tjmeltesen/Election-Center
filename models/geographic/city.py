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
    from models.geographic.county import County


class CityBase(SQLModel):
    """Validate supplied fields for a city."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
    }

    county_id: int = Field(default=None, gt=0, le=2147483647)
    city_name: GeographyName = Field(default=None, min_length=1, max_length=255)


class City(SQLModel, table=True):
    """City table with validated names and unused-only parent changes."""

    __tablename__: ClassVar[str] = "city"
    __table_args__ = (
        Index("county_id", "county_id"),
        ForeignKeyConstraint(
            ["county_id"], ["county.county_id"], ondelete="RESTRICT", onupdate="CASCADE"
        ),
        UniqueConstraint("county_id", "city_name"),
    )
    city_id: int = Field(default=None, primary_key=True)
    county_id: int = Field(nullable=False)
    city_name: str = Field(max_length=255, nullable=False)

    county: County = Relationship()

    @classmethod
    def get_by_county(cls, county_id: int) -> list[Self]:
        return cls.get_all(col(cls.county_id) == county_id)

    @classmethod
    def get_by_name(cls, county_id: int, city_name: str) -> Self | None:
        return DBService.execute(
            select(cls).where(
                col(cls.county_id) == county_id, col(cls.city_name) == city_name
            )
        ).first()

    @classmethod
    def get_by_id(cls, identifier: int) -> Self | None:
        """Return the city with this primary key, or None if absent."""
        return DBService.execute(
            select(cls).where(col(cls.city_id) == identifier)
        ).first()

    @classmethod
    def get_all(cls, *conditions: object) -> list[Self]:
        """Return matching city rows ordered by name and primary key."""
        return list(
            DBService.execute(
                select(cls)
                .where(*conditions)  # type: ignore[arg-type]
                .order_by(col(cls.city_name), col(cls.city_id))
            ).all()
        )

    @classmethod
    def create(cls, *, actor_user_id: int, **values: object) -> Self:
        """Validate CityBase fields and insert a city with its audit.

        actor_user_id identifies an existing signed-in account. The insert and
        audit share a transaction; a failed audit rolls back the insert.

        Returns the stored city. Raises ValueError for invalid input and
        GeographyValidationError for recognized database constraint violations.
        """
        missing = {
            field: "Field required"
            for field in ("county_id", "city_name")
            if field not in values
        }
        if missing:
            raise ValueError(missing)
        try:
            submitted = CityBase.model_validate(values)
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
            geography_error(error, "city")
        return record

    def update(self, *, actor_user_id: int, **values: object) -> bool:
        """Validate supplied CityBase fields and audit stored changes.

        Omitted fields remain unchanged; parent moves require an unused row.
        Locks the stored row while comparing and saving changes, and only
        updates this instance after the transaction succeeds.

        Returns True when a value changed. Raises ValueError for invalid input or
        identity, and GeographyValidationError for a missing row or recognized
        database constraint violation.
        """
        if self.city_id is None or self.city_id <= 0:
            raise ValueError("An existing city is required")
        try:
            submitted = CityBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        supplied = submitted.model_dump(exclude_unset=True)
        if not supplied:
            return False
        try:
            with DBService.transaction():
                previous = DBService.execute(
                    select(type(self))
                    .where(col(type(self).city_id) == self.city_id)
                    .with_for_update()
                ).first()
                if previous is None:
                    raise GeographyValidationError(
                        {"save": "This city no longer exists"},
                        HTTPStatus.NOT_FOUND,
                    )
                changes = {
                    name: value
                    for name, value in supplied.items()
                    if getattr(previous, name) != value
                }
                if not changes:
                    return False
                if "county_id" in changes:
                    require_unused_for_parent_change("city", self.city_id)
                labels = {"city_name": "name", "county_id": "county"}
                summary = "; ".join(
                    f"{labels.get(name, name)}: {getattr(previous, name)} -> {value}"
                    for name, value in changes.items()
                )
                DBService.execute(
                    update(type(self))
                    .where(col(type(self).city_id) == self.city_id)
                    .values(**changes)
                    .execution_options(synchronize_session=False)
                )
                self.audit(actor_user_id, "geography_updated", summary)
        except IntegrityError as error:
            geography_error(error, "city", updating=True)
        self.sqlmodel_update(supplied)
        return True

    def remove(self, *, actor_user_id: int) -> str:
        """Delete this city and append its audit event atomically.

        Returns the deleted name. Locks the stored row; database foreign keys
        prevent deleting referenced rows. Raises ValueError for invalid identity
        and GeographyValidationError for a missing row or dependency conflict.
        """
        if self.city_id is None or self.city_id <= 0:
            raise ValueError("An existing city is required")
        try:
            with DBService.transaction():
                previous = DBService.execute(
                    select(type(self))
                    .where(col(type(self).city_id) == self.city_id)
                    .with_for_update()
                ).first()
                if previous is None:
                    raise GeographyValidationError(
                        {"save": "This city no longer exists"},
                        HTTPStatus.NOT_FOUND,
                    )
                name = previous.city_name
                summary = previous.creation_summary()
                DBService.execute(
                    delete(type(self)).where(col(type(self).city_id) == self.city_id)
                )
                previous.audit(actor_user_id, "geography_deleted", summary)
        except IntegrityError as error:
            geography_error(error, "city", deleting=True)
        return name

    def creation_summary(self) -> str:
        """Return the parent/code and name used in creation/deletion audit text."""
        return f"county_id={self.county_id}; name={self.city_name}"

    def audit(self, actor_user_id: int, action: str, summary: str) -> None:
        """Append a city event through the shared geography audit functions."""
        from models.auditing.geo_audit import record_model_geography

        record_model_geography(self, actor_user_id, action, self.city_id, summary)
