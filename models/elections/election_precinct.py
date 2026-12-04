"""Typed mappings of the existing MySQL schema; no schema changes on startup."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar, Self

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlmodel import (
    Field,
    ForeignKeyConstraint,
    Index,
    Relationship,
    SQLModel,
    col,
    delete,
    select,
    update,
)

from models.dbservice import DBService
from services.security.submissionValidation import field_errors

if TYPE_CHECKING:
    from models.elections.election import Election
    from models.geographic.precinct import Precinct


class ElectionPrecinctBase(SQLModel):
    """Validate supplied election participation fields."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
    }

    election_id: int = Field(default=None, gt=0)
    precinct_id: int = Field(default=None, gt=0)


class ElectionPrecinct(SQLModel, table=True):
    __tablename__: ClassVar[str] = "election_precinct"
    __table_args__ = (
        Index("election_id", "election_id"),
        Index("precinct_id", "precinct_id"),
        ForeignKeyConstraint(
            ["election_id"],
            ["election.election_id"],
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        ForeignKeyConstraint(
            ["precinct_id"],
            ["precinct.precinct_id"],
            ondelete="RESTRICT",
            onupdate="CASCADE",
        ),
    )
    election_id: int = Field(primary_key=True)
    precinct_id: int = Field(primary_key=True)

    election: Election = Relationship()
    precinct: Precinct = Relationship()

    @classmethod
    def precinct_ids_for_election(cls, election_id: int) -> list[int]:
        """Ids of the precincts in this election, smallest first."""
        return list(
            DBService.execute(
                select(cls.precinct_id)
                .where(col(cls.election_id) == election_id)
                .order_by(col(cls.precinct_id))
            ).all()
        )

    @classmethod
    def create(cls, **values: object) -> Self:
        """Validate positive election/precinct IDs, insert, and return their link.

        Raises ValueError for invalid inputs. The database enforces foreign keys
        and uniqueness of the composite key.
        """
        from models.ballot_aggregation import lock_election

        missing = {
            field: "Field required"
            for field in ("election_id", "precinct_id")
            if field not in values
        }
        if missing:
            raise ValueError(missing)
        try:
            submitted = ElectionPrecinctBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        record = cls(**submitted.model_dump())
        with DBService.transaction():
            lock_election(record.election_id)
            DBService.execute(record)
        return record

    def update(self, **values: object) -> None:
        """Replace supplied link IDs, selecting the row by this instance's old pair.

        Omitted IDs remain unchanged. Mutates the instance only after a successful
        write; database constraints reject missing references or duplicate pairs.

        Raises:
            ValueError: Original IDs are not positive, inputs are invalid, or the
                original election/precinct link no longer exists.
        """
        from models.ballot_aggregation import lock_election

        if (
            self.election_id is None
            or self.precinct_id is None
            or self.election_id <= 0
            or self.precinct_id <= 0
        ):
            raise ValueError("An existing election/precinct link is required")
        try:
            submitted = ElectionPrecinctBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        changes = submitted.model_dump(exclude_unset=True)
        if not changes:
            return
        with DBService.transaction():
            for election_id in sorted(
                {self.election_id, changes.get("election_id", self.election_id)}
            ):
                lock_election(election_id)
            if any(getattr(self, field) != value for field, value in changes.items()):
                self._require_no_ballot()
            result = DBService.execute(
                update(type(self))
                .where(*self._key())  # type: ignore[arg-type]
                .values(**changes)
                .execution_options(synchronize_session=False)
            )
            if result.rowcount == 0:
                raise ValueError("Election/precinct link does not exist")
        self.sqlmodel_update(changes)

    def _key(self) -> tuple[object, ...]:
        return (
            col(type(self).election_id) == self.election_id,
            col(type(self).precinct_id) == self.precinct_id,
        )

    def _require_no_ballot(self) -> None:
        from models.ballot_aggregation import retained_ballot_exists

        if retained_ballot_exists(self.election_id, precinct_id=self.precinct_id):
            raise ValueError(
                "This participation has a retained ballot and cannot be changed"
            )

    def remove(self) -> None:
        """Remove participation unless a retained ballot depends on it."""
        from models.ballot_aggregation import lock_election

        if (
            self.election_id is None
            or self.precinct_id is None
            or min(self.election_id, self.precinct_id) <= 0
        ):
            raise ValueError("An existing election/precinct link is required")
        try:
            with DBService.transaction():
                lock_election(self.election_id)
                self._require_no_ballot()
                result = DBService.execute(delete(type(self)).where(*self._key()))  # type: ignore[arg-type]
                if result.rowcount == 0:
                    raise ValueError("Election/precinct link does not exist")
        except IntegrityError as error:
            if getattr(error.orig, "args", (None,))[0] == 1451:
                raise ValueError(
                    "This participation still has dependent records"
                ) from None
            raise
