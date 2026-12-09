"""SQLModel mapping and input for race."""

from typing import TYPE_CHECKING, ClassVar, Self

from sqlmodel import (
    CheckConstraint,
    Field,
    Index,
    Relationship,
    SQLModel,
    UniqueConstraint,
    col,
    delete,
    select,
)

from models.dbservice import DBService

if TYPE_CHECKING:
    from models.elections.candidate import Candidate


class RaceBase(SQLModel):
    """Validate supplied race fields."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
        "str_strip_whitespace": True,
    }

    election_id: int = Field(default=None, gt=0, le=2_147_483_647)
    name: str = Field(default=None, min_length=1, max_length=255)
    display_order: int = Field(default=0, ge=0, le=2_147_483_647)
    office_name: str | None = Field(default=None, min_length=1, max_length=255)
    constituency_id: int | None = Field(default=None, gt=0, le=2_147_483_647)
    term_length_years: int | None = Field(default=None, ge=1, le=2_147_483_647)
    unopposed: bool = True


class Race(SQLModel, table=True):
    """Named contest in an election."""

    __tablename__: ClassVar[str] = "race"
    __table_args__ = (
        UniqueConstraint("election_id", "race_id"),
        UniqueConstraint("election_id", "name"),
        Index("ix_race_order", "election_id", "display_order", "race_id"),
        CheckConstraint("display_order >= 0"),
        CheckConstraint("CHAR_LENGTH(TRIM(name)) > 0"),
    )

    race_id: int = Field(default=None, primary_key=True)
    election_id: int = Field(foreign_key="election.election_id", ondelete="CASCADE")
    name: str = Field(max_length=255)
    display_order: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    office_name: str | None = Field(default=None, max_length=255)
    constituency_id: int | None = Field(
        default=None, foreign_key="electoral_constituency.constituency_id"
    )
    term_length_years: int | None = Field(default=None)
    unopposed: bool = Field(default=True, sa_column_kwargs={"server_default": "1"})

    candidates: list["Candidate"] = Relationship(
        back_populates="race", passive_deletes="all"
    )

    @classmethod
    def create(cls, *, actor_user_id: int, **values: object) -> Self:
        """Create an unlinked race and return its stored ID and fields."""
        from models.elections.guards import lock_source_election

        data = RaceBase.model_validate(values)
        missing = {
            field: "Field required"
            for field in ("election_id", "name")
            if field not in data.model_fields_set
        }
        if missing:
            raise ValueError(missing)
        with DBService.transaction():
            lock_source_election(data.election_id, actor_user_id)
            return DBService.execute(cls.model_validate(data))

    @classmethod
    def update(cls, race_id: int, *, actor_user_id: int, **values: object) -> Self:
        """Modify a race's name or order and return its stored record."""
        from models.elections.guards import (
            lock_source_election,
            require_editable_sources,
        )

        if "election_id" in values:
            raise ValueError({"election_id": "Extra inputs are not permitted"})
        if "constituency_id" in values:
            raise ValueError({"constituency_id": "Extra inputs are not permitted"})
        changes = RaceBase.model_validate(values).model_dump(exclude_unset=True)
        with DBService.transaction():
            election = lock_source_election(
                cls.require_by_id(race_id).election_id, actor_user_id
            )
            record = cls.require_by_id(race_id, lock=True)
            if any(getattr(record, field) != value for field, value in changes.items()):
                require_editable_sources(election, race_id=race_id)
                record.sqlmodel_update(changes)
                DBService.execute(record)
            return record

    @classmethod
    def remove(cls, race_id: int, *, actor_user_id: int) -> str:
        """Delete a race (candidates and precinct links go too), return its name."""
        from models.elections.guards import (
            lock_source_election,
            require_editable_sources,
        )

        with DBService.transaction():
            election = lock_source_election(
                cls.require_by_id(race_id).election_id, actor_user_id
            )
            record = cls.require_by_id(race_id, lock=True)
            require_editable_sources(election, race_id=race_id)
            DBService.execute(delete(cls).where(col(cls.race_id) == race_id))
            return record.name

    @classmethod
    def get_by_id(cls, race_id: int) -> Self | None:
        """Get a race by id, or None."""
        return DBService.execute(select(cls).where(col(cls.race_id) == race_id)).first()

    @classmethod
    def get_by_name(cls, election_id: int, name: str) -> Self | None:
        """Get a race by exact title within one election, or None."""
        return DBService.execute(
            select(cls).where(
                col(cls.election_id) == election_id, col(cls.name) == name
            )
        ).first()

    @classmethod
    def get_filtered(
        cls, election_id: int | None = None, office_name: str | None = None
    ) -> list[Self]:
        """Races for the optional filters, by election then title."""
        from models.elections.election import like_contains

        query = select(cls).order_by(col(cls.election_id), col(cls.name))
        if election_id is not None:
            query = query.where(col(cls.election_id) == election_id)
        if office_name is not None:
            query = query.where(
                col(cls.office_name).like(like_contains(office_name), escape="\\")
            )
        return list(DBService.execute(query).all())

    @classmethod
    def list_for_election(cls, election_id: int) -> list[Self]:
        """Return all races in election display order, breaking ties by ID."""
        from models.elections.guards import positive_id

        return list(
            DBService.execute(
                select(cls)
                .where(col(cls.election_id) == positive_id(election_id))
                .order_by(col(cls.display_order), col(cls.race_id))
            ).all()
        )

    @classmethod
    def require_by_id(cls, race_id: int, *, lock: bool = False) -> Self:
        from models.elections.guards import positive_id

        query = select(cls).where(col(cls.race_id) == positive_id(race_id))
        record = DBService.execute(query.with_for_update() if lock else query).first()
        if record is None:
            raise ValueError("Race does not exist")
        return record


def getCandidates(race: Race) -> list["Candidate"]:
    """UC13.1 / UC13.2: candidates contesting this race (for ballot + profile)."""
    from models.elections.candidate import Candidate

    return Candidate.list_for_race_id(race.race_id)
