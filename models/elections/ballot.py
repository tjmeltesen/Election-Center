"""PDF ballot APIs — UC9 create/load/races, UC12 activate/deactivate."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar, Self

from pydantic import NaiveDatetime
from sqlalchemy import or_
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import selectinload
from sqlmodel import (
    CheckConstraint,
    Field,
    ForeignKeyConstraint,
    Relationship,
    SQLModel,
    UniqueConstraint,
    col,
    select,
)

from models.dbservice import DBService
from models.elections.race import Race

if TYPE_CHECKING:
    from models.elections.election_precinct import ElectionPrecinct


class BallotBase(SQLModel):
    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
    }

    election_id: int = Field(default=None, gt=0, le=2_147_483_647)
    precinct_id: int = Field(default=None, gt=0, le=2_147_483_647)
    activation_start: NaiveDatetime | None = None
    activation_end: NaiveDatetime | None = None


class Ballot(SQLModel, table=True):
    """One ballot per participating election/precinct pair (UC9)."""

    __tablename__: ClassVar[str] = "ballot"
    __table_args__ = (
        UniqueConstraint("election_id", "precinct_id"),
        ForeignKeyConstraint(
            ("election_id", "precinct_id"),
            ("election_precinct.election_id", "election_precinct.precinct_id"),
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "(activation_start IS NULL AND activation_end IS NULL) OR "
            "(activation_start IS NOT NULL AND activation_end IS NOT NULL "
            "AND activation_start < activation_end)"
        ),
    )

    ballot_id: int = Field(default=None, primary_key=True)
    election_id: int
    precinct_id: int
    activation_start: NaiveDatetime | None = Field(
        default=None, sa_type=DATETIME(fsp=6)
    )
    activation_end: NaiveDatetime | None = Field(
        default=None, sa_type=DATETIME(fsp=6)
    )

    participation: ElectionPrecinct = Relationship()

    @classmethod
    def create(cls, **values: object) -> Self:
        """UC9: create Ballot = Election + Precinct (activation is UC12)."""
        from models.elections.election_precinct import ElectionPrecinct

        data = BallotBase.model_validate(values)
        missing = {
            field: "Field required"
            for field in ("election_id", "precinct_id")
            if field not in data.model_fields_set
        }
        if missing:
            raise ValueError(missing)
        if data.activation_start is not None or data.activation_end is not None:
            raise ValueError("Activation is set by the precinct manager (UC12)")
        with DBService.transaction():
            if (
                DBService.execute(
                    select(ElectionPrecinct).where(
                        col(ElectionPrecinct.election_id) == data.election_id,
                        col(ElectionPrecinct.precinct_id) == data.precinct_id,
                    )
                ).first()
                is None
            ):
                raise ValueError("Precinct does not participate in this election")
            existing = DBService.execute(
                select(cls).where(
                    col(cls.election_id) == data.election_id,
                    col(cls.precinct_id) == data.precinct_id,
                )
            ).first()
            if existing is not None:
                raise ValueError("Ballot already exists for this precinct")
            return DBService.execute(
                cls(
                    election_id=data.election_id,
                    precinct_id=data.precinct_id,
                )
            )

    def activate(
        self, activation_start: object, activation_end: object
    ) -> Self:
        """UC12: open this precinct ballot for a particular time window."""
        window = BallotBase.model_validate(
            {
                "election_id": self.election_id,
                "precinct_id": self.precinct_id,
                "activation_start": activation_start,
                "activation_end": activation_end,
            }
        )
        if window.activation_start is None or window.activation_end is None:
            raise ValueError("Activation requires a start and end time")
        if window.activation_start >= window.activation_end:
            raise ValueError("Activation end must be after start")
        self.activation_start = window.activation_start
        self.activation_end = window.activation_end
        return DBService.execute(self)

    def deactivate(self) -> Self:
        """UC12: clear activation so the ballot is not open for voting."""
        self.activation_start = None
        self.activation_end = None
        return DBService.execute(self)


def getBallot(election_id: int, precinct_id: int) -> Ballot:
    """UC9: one shared ballot for all voters in this election/precinct."""
    ballot = DBService.execute(
        select(Ballot).where(
            col(Ballot.election_id) == election_id,
            col(Ballot.precinct_id) == precinct_id,
        )
    ).first()
    if ballot is None:
        raise ValueError("Ballot not found")
    return ballot


def getRaces(ballot: Ballot) -> list[Race]:
    """UC13.1 / UC13.4: races on this ballot (election-wide or precinct constituency)."""
    from models.precincts.links import PrecinctConstituency

    return list(
        DBService.execute(
            select(Race)
            .outerjoin(
                PrecinctConstituency,
                (col(PrecinctConstituency.constituency_id) == col(Race.constituency_id))
                & (col(PrecinctConstituency.precinct_id) == ballot.precinct_id),
            )
            .where(
                col(Race.election_id) == ballot.election_id,
                or_(
                    col(Race.constituency_id).is_(None),
                    col(PrecinctConstituency.precinct_id).is_not(None),
                ),
            )
            .options(selectinload(Race.candidates))
            .order_by(col(Race.display_order), col(Race.race_id))
        ).all()
    )
