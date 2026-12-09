"""Typed mappings of the existing MySQL schema; no schema changes on startup."""

from __future__ import annotations

from http import HTTPStatus
from typing import ClassVar, Self

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlmodel import (
    Field,
    ForeignKeyConstraint,
    Index,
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


class ConstituencyBase(SQLModel):
    """Validate supplied fields for a constituency."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
    }

    city_id: int = Field(default=None, gt=0, le=2147483647)
    constituency_name: GeographyName = Field(default=None, min_length=1, max_length=255)


class Constituency(SQLModel, table=True):
    """Electoral constituency with unused-only city changes and validated names."""

    __tablename__: ClassVar[str] = "electoral_constituency"
    __table_args__ = (
        Index("city_id", "city_id"),
        ForeignKeyConstraint(
            ["city_id"], ["city.city_id"], ondelete="RESTRICT", onupdate="CASCADE"
        ),
        UniqueConstraint("city_id", "constituency_name"),
        UniqueConstraint("constituency_id", "city_id"),
    )
    constituency_id: int = Field(default=None, primary_key=True)
    city_id: int = Field(nullable=False)
    constituency_name: str = Field(max_length=255, nullable=False)

    @classmethod
    def get_by_city(cls, city_id: int) -> list[Self]:
        return cls.get_all(col(cls.city_id) == city_id)

    @classmethod
    def get_by_name(cls, city_id: int, constituency_name: str) -> Self | None:
        return DBService.execute(
            select(cls).where(
                col(cls.city_id) == city_id,
                col(cls.constituency_name) == constituency_name,
            )
        ).first()

    @classmethod
    def get_by_id(cls, identifier: int) -> Self | None:
        """Return the constituency with this primary key, or None if absent."""
        return DBService.execute(
            select(cls).where(col(cls.constituency_id) == identifier)
        ).first()

    @classmethod
    def get_all(cls, *conditions: object) -> list[Self]:
        """Return matching constituency rows ordered by name and primary key."""
        return list(
            DBService.execute(
                select(cls)
                .where(*conditions)  # type: ignore[arg-type]
                .order_by(col(cls.constituency_name), col(cls.constituency_id))
            ).all()
        )

    @classmethod
    def create(cls, *, actor_user_id: int, **values: object) -> Self:
        """Validate ConstituencyBase fields and insert a constituency with its audit.

        actor_user_id identifies an existing signed-in account. The insert and
        audit share a transaction; a failed audit rolls back the insert.

        Returns the stored constituency. Raises ValueError for invalid input and
        GeographyValidationError for recognized database constraint violations.
        """
        missing = {
            field: "Field required"
            for field in ("city_id", "constituency_name")
            if field not in values
        }
        if missing:
            raise ValueError(missing)
        try:
            submitted = ConstituencyBase.model_validate(values)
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
            geography_error(error, "constituency")
        return record

    def update(self, *, actor_user_id: int, **values: object) -> bool:
        """Validate supplied ConstituencyBase fields and audit stored changes.

        Omitted fields remain unchanged; parent moves require an unused row.
        Locks the stored row while comparing and saving changes, and only
        updates this instance after the transaction succeeds.

        Returns True when a value changed. Raises ValueError for invalid input or
        identity, and GeographyValidationError for a missing row or recognized
        database constraint violation.
        """
        if self.constituency_id is None or self.constituency_id <= 0:
            raise ValueError("An existing constituency is required")
        try:
            submitted = ConstituencyBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        supplied = submitted.model_dump(exclude_unset=True)
        if not supplied:
            return False
        try:
            with DBService.transaction():
                previous = DBService.execute(
                    select(type(self))
                    .where(col(type(self).constituency_id) == self.constituency_id)
                    .with_for_update()
                ).first()
                if previous is None:
                    raise GeographyValidationError(
                        {"save": "This constituency no longer exists"},
                        HTTPStatus.NOT_FOUND,
                    )
                changes = {
                    name: value
                    for name, value in supplied.items()
                    if getattr(previous, name) != value
                }
                if not changes:
                    return False
                if "city_id" in changes:
                    require_unused_for_parent_change(
                        "constituency", self.constituency_id
                    )
                labels = {"constituency_name": "name", "city_id": "city"}
                summary = "; ".join(
                    f"{labels.get(name, name)}: {getattr(previous, name)} -> {value}"
                    for name, value in changes.items()
                )
                DBService.execute(
                    update(type(self))
                    .where(col(type(self).constituency_id) == self.constituency_id)
                    .values(**changes)
                    .execution_options(synchronize_session=False)
                )
                self.audit(actor_user_id, "geography_updated", summary)
        except IntegrityError as error:
            geography_error(error, "constituency", updating=True)
        self.sqlmodel_update(supplied)
        return True

    def remove(self, *, actor_user_id: int) -> str:
        """Delete this constituency and append its audit event atomically.

        Returns the deleted name. Locks the stored row; database foreign keys
        prevent deleting referenced rows. Raises ValueError for invalid identity
        and GeographyValidationError for a missing row or dependency conflict.
        """
        if self.constituency_id is None or self.constituency_id <= 0:
            raise ValueError("An existing constituency is required")
        try:
            with DBService.transaction():
                previous = DBService.execute(
                    select(type(self))
                    .where(col(type(self).constituency_id) == self.constituency_id)
                    .with_for_update()
                ).first()
                if previous is None:
                    raise GeographyValidationError(
                        {"save": "This constituency no longer exists"},
                        HTTPStatus.NOT_FOUND,
                    )
                name = previous.constituency_name
                summary = previous.creation_summary()
                DBService.execute(
                    delete(type(self)).where(
                        col(type(self).constituency_id) == self.constituency_id
                    )
                )
                previous.audit(actor_user_id, "geography_deleted", summary)
        except IntegrityError as error:
            geography_error(error, "constituency", deleting=True)
        return name

    def creation_summary(self) -> str:
        """Return the parent/code and name used in creation/deletion audit text."""
        return f"city_id={self.city_id}; name={self.constituency_name}"

    def audit(self, actor_user_id: int, action: str, summary: str) -> None:
        """Append a constituency event through the shared geography audit functions."""
        from models.auditing.geo_audit import record_model_geography

        record_model_geography(
            self, actor_user_id, action, self.constituency_id, summary
        )
