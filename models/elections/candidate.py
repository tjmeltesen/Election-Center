"""SQLModel mapping and input for candidate."""

from __future__ import annotations

from typing import ClassVar, Self

from sqlmodel import (
    CheckConstraint,
    Field,
    Index,
    Relationship,
    SQLModel,
    Text,
    UniqueConstraint,
    col,
    delete,
    select,
)

from models.dbservice import DBService
from models.elections.race import Race


class CandidateBase(SQLModel):
    """Validate supplied candidate fields."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
        "str_strip_whitespace": True,
    }

    race_id: int = Field(default=None, gt=0, le=2_147_483_647)
    name: str = Field(default=None, min_length=1, max_length=255)
    display_order: int = Field(default=0, ge=0, le=2_147_483_647)
    vote_count: int = Field(default=0, ge=0, le=2_147_483_647)
    party_affiliation: str | None = Field(default=None, max_length=255)
    biography: str | None = Field(default=None, max_length=5000)
    platform_summary: str | None = Field(default=None, max_length=5000)


class Candidate(SQLModel, table=True):
    """Named candidate in a race."""

    __tablename__: ClassVar[str] = "candidate"
    __table_args__ = (
        UniqueConstraint("race_id", "name"),
        Index("ix_candidate_order", "race_id", "display_order", "candidate_id"),
        CheckConstraint("display_order >= 0"),
        CheckConstraint("vote_count >= 0"),
        CheckConstraint("CHAR_LENGTH(TRIM(name)) > 0"),
    )

    candidate_id: int = Field(default=None, primary_key=True)
    race_id: int = Field(foreign_key="race.race_id", ondelete="CASCADE")
    name: str = Field(max_length=255)
    display_order: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    vote_count: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    party_affiliation: str | None = Field(default=None, max_length=255)
    biography: str | None = Field(default=None, sa_type=Text)
    platform_summary: str | None = Field(default=None, sa_type=Text)
    race: Race = Relationship(back_populates="candidates")

    @classmethod
    def get_by_id(cls, candidate_id: int, *, lock: bool = False) -> Self | None:
        """Get a candidate by id, or None (lock=True locks the row, use inside a transaction)."""
        query = select(cls).where(col(cls.candidate_id) == candidate_id)
        if lock:
            query = query.with_for_update().execution_options(populate_existing=True)
        return DBService.execute(query).first()

    @classmethod
    def get_by_name(cls, race_id: int, name: str) -> Self | None:
        """Get a candidate by exact name within one race, or None."""
        return DBService.execute(
            select(cls).where(col(cls.race_id) == race_id, col(cls.name) == name)
        ).first()

    @classmethod
    def create(cls, *, actor_user_id: int, **values: object) -> Self:
        """Create a candidate with its permanent race association."""
        from models.elections.guards import (
            lock_source_election,
            require_editable_sources,
        )

        if "vote_count" in values:
            raise ValueError({"vote_count": "Vote count is not permitted"})
        data = CandidateBase.model_validate(values)
        missing = {
            field: "Field required"
            for field in ("race_id", "name")
            if field not in data.model_fields_set
        }
        if missing:
            raise ValueError(missing)
        with DBService.transaction():
            election = lock_source_election(
                Race.require_by_id(data.race_id).election_id, actor_user_id
            )
            race = Race.require_by_id(data.race_id, lock=True)
            require_editable_sources(election, race_id=race.race_id)
            return DBService.execute(cls.model_validate(data))

    @classmethod
    def update(cls, candidate_id: int, *, actor_user_id: int, **values: object) -> Self:
        """Modify a candidate's name or order and return its stored record."""
        from models.elections.guards import (
            lock_source_election,
            require_editable_sources,
        )

        if "vote_count" in values:
            raise ValueError({"vote_count": "Vote count is not permitted"})
        if "race_id" in values:
            raise ValueError({"race_id": "Extra inputs are not permitted"})
        changes = CandidateBase.model_validate(values).model_dump(exclude_unset=True)
        with DBService.transaction():
            race = Race.require_by_id(cls._require_by_id(candidate_id).race_id)
            election = lock_source_election(race.election_id, actor_user_id)
            record = cls._require_by_id(candidate_id, lock=True)
            if any(getattr(record, field) != value for field, value in changes.items()):
                require_editable_sources(election, race_id=race.race_id)
                record.sqlmodel_update(changes)
                DBService.execute(record)
            return record

    @classmethod
    def remove(cls, candidate_id: int, *, actor_user_id: int) -> str:
        """Delete a candidate, return their name."""
        from models.elections.guards import (
            lock_source_election,
            require_editable_sources,
        )

        with DBService.transaction():
            race = Race.require_by_id(cls._require_by_id(candidate_id).race_id)
            election = lock_source_election(race.election_id, actor_user_id)
            record = cls._require_by_id(candidate_id, lock=True)
            require_editable_sources(election, race_id=race.race_id)
            DBService.execute(delete(cls).where(col(cls.candidate_id) == candidate_id))
            return record.name

    @classmethod
    def list_for_race_id(cls, race_id: int) -> list[Self]:
        """Return all candidates in race display order, breaking ties by ID."""
        from models.elections.guards import positive_id

        return list(
            DBService.execute(
                select(cls)
                .where(col(cls.race_id) == positive_id(race_id))
                .order_by(col(cls.display_order), col(cls.candidate_id))
            ).all()
        )

    @classmethod
    def list_for_race(cls, race: Race) -> list[Self]:
        return cls.list_for_race_id(race.race_id)

    @classmethod
    def _require_by_id(cls, candidate_id: int, *, lock: bool = False) -> Self:
        from models.elections.guards import positive_id

        query = select(cls).where(col(cls.candidate_id) == positive_id(candidate_id))
        if lock:
            query = query.with_for_update().execution_options(populate_existing=True)
        record = DBService.execute(query).first()
        if record is None:
            raise ValueError("Candidate does not exist")
        return record

    @classmethod
    def increment_vote_count(cls, candidate_id: int) -> Self:
        """Add one vote to a candidate and return the updated record."""
        with DBService.transaction():
            record = cls._require_by_id(candidate_id, lock=True)
            record.vote_count += 1
            DBService.execute(record)
            return record
