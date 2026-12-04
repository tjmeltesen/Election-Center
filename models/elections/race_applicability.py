"""SQLModel mapping and input for race applicability."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar, Self

from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import (
    Field,
    ForeignKeyConstraint,
    Index,
    Relationship,
    SQLModel,
    col,
    delete,
    select,
)

from models.dbservice import DBService
from models.elections.race import Race

if TYPE_CHECKING:
    from models.elections.election_precinct import ElectionPrecinct


class RaceApplicabilityBase(SQLModel):
    """Validate supplied race applicability fields."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
        "str_strip_whitespace": True,
    }

    election_id: int = Field(gt=0, le=2_147_483_647)
    precinct_id: int = Field(gt=0, le=2_147_483_647)
    race_id: int = Field(gt=0, le=2_147_483_647)


class RaceApplicability(SQLModel, table=True):
    """Explicit link from a race to a participating precinct."""

    __tablename__: ClassVar[str] = "race_applicability"
    __table_args__ = (
        ForeignKeyConstraint(
            ("election_id", "precinct_id"),
            ("election_precinct.election_id", "election_precinct.precinct_id"),
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ("election_id", "race_id"),
            ("race.election_id", "race.race_id"),
            ondelete="CASCADE",
        ),
        Index("ix_race_applicability_race", "election_id", "race_id"),
    )

    election_id: int = Field(primary_key=True)
    precinct_id: int = Field(primary_key=True)
    race_id: int = Field(primary_key=True)

    race: Race = Relationship(sa_relationship_kwargs={"viewonly": True})
    participation: ElectionPrecinct = Relationship()

    @classmethod
    def create(cls, *, actor_user_id: int, **values: object) -> Self:
        """Link the race to a participating precinct in the same election."""
        from models.ballot_aggregation import (
            lock_source_election,
            require_editable_sources,
            require_participation,
        )

        data = RaceApplicabilityBase.model_validate(values)
        with DBService.transaction():
            election = lock_source_election(data.election_id, actor_user_id)
            require_participation(data.election_id, data.precinct_id)
            if Race.require_by_id(data.race_id).election_id != data.election_id:
                raise ValueError("Race does not belong to this election")
            if DBService.execute(
                select(cls).where(*cls._key(data)).with_for_update()
            ).first():
                raise ValueError("Race is already linked to this precinct")
            require_editable_sources(election, precinct_id=data.precinct_id)
            return DBService.execute(cls.model_validate(data))

    @classmethod
    def remove(cls, *, actor_user_id: int, **values: object) -> None:
        """Remove one explicit applicability link."""
        from models.ballot_aggregation import (
            lock_source_election,
            require_editable_sources,
            require_participation,
        )

        data = RaceApplicabilityBase.model_validate(values)
        with DBService.transaction():
            election = lock_source_election(data.election_id, actor_user_id)
            require_participation(data.election_id, data.precinct_id)
            key = cls._key(data)
            query = select(cls).where(*key).with_for_update()
            if DBService.execute(query).first() is None:
                raise ValueError("Race applicability link does not exist")
            require_editable_sources(election, precinct_id=data.precinct_id)
            DBService.execute(delete(cls).where(*key))

    @classmethod
    def list_for_precinct(cls, election_id: int, precinct_id: int) -> list[Self]:
        """Return a precinct's applicability links in race display order."""
        from models.ballot_aggregation import positive_id

        return list(
            DBService.execute(
                select(cls)
                .join(cls.race)  # type: ignore[arg-type]
                .where(
                    col(cls.election_id) == positive_id(election_id),
                    col(cls.precinct_id) == positive_id(precinct_id),
                )
                .order_by(col(Race.display_order), col(Race.race_id))
            ).all()
        )

    @classmethod
    def precinct_ids_for_race(cls, election_id: int, race_id: int) -> list[int]:
        """Ids of the precincts where a race is voted on."""
        return list(
            DBService.execute(
                select(cls.precinct_id)
                .where(col(cls.election_id) == election_id, col(cls.race_id) == race_id)
                .order_by(col(cls.precinct_id))
            ).all()
        )

    @classmethod
    def _key(
        cls,
        data: RaceApplicabilityBase,
    ) -> tuple[ColumnElement[bool], ...]:
        return (
            col(cls.election_id) == data.election_id,
            col(cls.precinct_id) == data.precinct_id,
            col(cls.race_id) == data.race_id,
        )
