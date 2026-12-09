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
from models.elections.election_precinct import ElectionPrecinct
from models.geographic.errors import (
    GeographyValidationError,
    field_errors,
    geography_error,
)
from services.security.submissionValidation import GeographyName

if TYPE_CHECKING:
    from models.geographic.city import City
    from models.elections.election import Election


class PrecinctBase(SQLModel):
    """Validate supplied fields for a precinct."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
    }

    city_id: int = Field(default=None, gt=0, le=2147483647)
    precinct_name: GeographyName = Field(default=None, min_length=1, max_length=255)
    constituency_id: int | None = Field(default=None, gt=0, le=2147483647)


class Precinct(SQLModel, table=True):
    """Precinct with validated name and optional same-city constituency mapping."""

    __tablename__: ClassVar[str] = "precinct"
    __table_args__ = (
        Index("city_id", "city_id"),
        ForeignKeyConstraint(
            ["city_id"], ["city.city_id"], ondelete="RESTRICT", onupdate="CASCADE"
        ),
        ForeignKeyConstraint(
            ["constituency_id", "city_id"],
            [
                "electoral_constituency.constituency_id",
                "electoral_constituency.city_id",
            ],
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        UniqueConstraint("city_id", "precinct_name"),
    )
    precinct_id: int = Field(default=None, primary_key=True)
    city_id: int = Field(nullable=False)
    constituency_id: int | None = Field(default=None)
    precinct_name: str = Field(max_length=255, nullable=False)

    city: City = Relationship()

    @classmethod
    def get_by_city(cls, city_id: int) -> list[Self]:
        return cls.get_all(col(cls.city_id) == city_id)

    @classmethod
    def get_by_name(cls, city_id: int, precinct_name: str) -> Self | None:
        return DBService.execute(
            select(cls).where(
                col(cls.city_id) == city_id, col(cls.precinct_name) == precinct_name
            )
        ).first()

    @classmethod
    def get_by_id(cls, identifier: int) -> Self | None:
        """Return the precinct with this primary key, or None if absent."""
        return DBService.execute(
            select(cls).where(col(cls.precinct_id) == identifier)
        ).first()

    @classmethod
    def get_all(cls, *conditions: object) -> list[Self]:
        """Return matching precinct rows ordered by name and primary key."""
        return list(
            DBService.execute(
                select(cls)
                .where(*conditions)  # type: ignore[arg-type]
                .order_by(col(cls.precinct_name), col(cls.precinct_id))
            ).all()
        )

    @classmethod
    def create(cls, *, actor_user_id: int, **values: object) -> Self:
        """Validate PrecinctBase fields and insert a precinct with its audit.

        actor_user_id identifies an existing signed-in account. The insert and
        audit share a transaction; a failed audit rolls back the insert.

        Returns the stored precinct. Raises ValueError for invalid input and
        GeographyValidationError for recognized database constraint violations.
        """
        missing = {
            field: "Field required"
            for field in ("city_id", "precinct_name")
            if field not in values
        }
        if missing:
            raise ValueError(missing)
        try:
            submitted = PrecinctBase.model_validate(values)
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
            geography_error(error, "precinct")
        return record

    def update(self, *, actor_user_id: int, **values: object) -> bool:
        """Validate supplied PrecinctBase fields and audit stored changes.

        Omitted fields remain unchanged; parent moves require an unused row.
        Locks the stored row while comparing and saving changes, and only
        updates this instance after the transaction succeeds.

        Returns True when a value changed. Raises ValueError for invalid input or
        identity, and GeographyValidationError for a missing row or recognized
        database constraint violation.
        """
        from models.elections.guards import database_utc_now, retained_ballot_exists

        if self.precinct_id is None or self.precinct_id <= 0:
            raise ValueError("An existing precinct is required")
        try:
            submitted = PrecinctBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        supplied = submitted.model_dump(exclude_unset=True)
        if not supplied:
            return False
        try:
            with DBService.transaction():
                elections = (
                    self._lock_participating_elections()
                    if {"precinct_name", "constituency_id"} & supplied.keys()
                    else []
                )
                previous = DBService.execute(
                    select(type(self))
                    .where(col(type(self).precinct_id) == self.precinct_id)
                    .with_for_update()
                ).first()
                if previous is None:
                    raise GeographyValidationError(
                        {"save": "This precinct no longer exists"},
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
                    require_unused_for_parent_change("precinct", self.precinct_id)
                if "constituency_id" in changes and elections:
                    now = database_utc_now()
                    if any(
                        election.start_date <= now < election.end_date
                        for election in elections
                    ):
                        raise GeographyValidationError(
                            {
                                "constituency_id": (
                                    "This precinct participates in an election that has started; "
                                    "its constituency cannot change until the election ends."
                                )
                            },
                            HTTPStatus.CONFLICT,
                        )
                if "precinct_name" in changes and elections:
                    now = database_utc_now()
                    if any(
                        election.start_date <= now
                        and retained_ballot_exists(
                            election.election_id, precinct_id=self.precinct_id
                        )
                        for election in elections
                    ):
                        raise GeographyValidationError(
                            {
                                "save": "This precinct has a ballot for a started election and cannot be renamed"
                            },
                            HTTPStatus.CONFLICT,
                        )
                labels = {"precinct_name": "name", "city_id": "city"}
                summary = "; ".join(
                    f"{labels.get(name, name)}: {getattr(previous, name)} -> {value}"
                    for name, value in changes.items()
                )
                DBService.execute(
                    update(type(self))
                    .where(col(type(self).precinct_id) == self.precinct_id)
                    .values(**changes)
                    .execution_options(synchronize_session=False)
                )
                self.audit(actor_user_id, "geography_updated", summary)
        except IntegrityError as error:
            geography_error(error, "precinct", updating=True)
        self.sqlmodel_update(supplied)
        return True

    def _lock_participating_elections(self) -> list[Election]:
        from models.elections.guards import lock_election

        query = (
            select(ElectionPrecinct.election_id)
            .where(col(ElectionPrecinct.precinct_id) == self.precinct_id)
            .order_by(col(ElectionPrecinct.election_id))
        )
        election_ids = list(DBService.execute(query).all())
        elections = [lock_election(election_id) for election_id in election_ids]
        current_ids = list(DBService.execute(query.with_for_update()).all())
        if current_ids != election_ids:
            raise GeographyValidationError(
                {
                    "save": "Election participation changed. Reload the form and try again."
                },
                HTTPStatus.CONFLICT,
            )
        return elections

    def remove(self, *, actor_user_id: int) -> str:
        """Delete this precinct and append its audit event atomically.

        Returns the deleted name. Locks the stored row; database foreign keys
        prevent deleting referenced rows. Raises ValueError for invalid identity
        and GeographyValidationError for a missing row or dependency conflict.
        """
        from models.elections.ballot import Ballot

        if self.precinct_id is None or self.precinct_id <= 0:
            raise ValueError("An existing precinct is required")
        try:
            with DBService.transaction():
                previous = DBService.execute(
                    select(type(self))
                    .where(col(type(self).precinct_id) == self.precinct_id)
                    .with_for_update()
                ).first()
                if previous is None:
                    raise GeographyValidationError(
                        {"save": "This precinct no longer exists"},
                        HTTPStatus.NOT_FOUND,
                    )
                if (
                    DBService.execute(
                        select(Ballot.ballot_id)
                        .where(col(Ballot.precinct_id) == self.precinct_id)
                        .limit(1)
                    ).first()
                    is not None
                ):
                    raise GeographyValidationError(
                        {
                            "save": "This precinct has retained ballots and cannot be deleted"
                        },
                        HTTPStatus.CONFLICT,
                    )
                name = previous.precinct_name
                summary = previous.creation_summary()
                DBService.execute(
                    delete(type(self)).where(
                        col(type(self).precinct_id) == self.precinct_id
                    )
                )
                previous.audit(actor_user_id, "geography_deleted", summary)
        except IntegrityError as error:
            geography_error(error, "precinct", deleting=True)
        return name

    def creation_summary(self) -> str:
        """Return the parent/code and name used in creation/deletion audit text."""
        return f"city_id={self.city_id}; name={self.precinct_name}"

    def audit(self, actor_user_id: int, action: str, summary: str) -> None:
        """Append a precinct event through the shared geography audit functions."""
        from models.auditing.geo_audit import record_model_geography

        record_model_geography(self, actor_user_id, action, self.precinct_id, summary)
