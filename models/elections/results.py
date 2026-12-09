"""UC14 per-precinct vote tallies and Poll Manager result declarations."""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar

from sqlalchemy.dialects.mysql import DATETIME, insert
from sqlmodel import Field, ForeignKeyConstraint, SQLModel, col, func, select

from models.dbservice import DBService
from models.elections.election_precinct import ElectionPrecinct


class PrecinctTally(SQLModel, table=True):
    """Votes for one candidate at one precinct; counts only, never voters."""

    __tablename__: ClassVar[str] = "precinct_tally"
    __table_args__ = (
        ForeignKeyConstraint(
            ("election_id", "precinct_id"),
            ("election_precinct.election_id", "election_precinct.precinct_id"),
            ondelete="CASCADE",
        ),
    )

    election_id: int = Field(primary_key=True)
    precinct_id: int = Field(primary_key=True)
    candidate_id: int = Field(
        primary_key=True, foreign_key="candidate.candidate_id", ondelete="CASCADE"
    )
    vote_count: int = Field(default=0, sa_column_kwargs={"server_default": "0"})

    @classmethod
    def increment(cls, election_id: int, precinct_id: int, candidate_id: int) -> None:
        """Add one vote inside the caller's vote transaction."""
        statement = insert(cls).values(
            election_id=election_id,
            precinct_id=precinct_id,
            candidate_id=candidate_id,
            vote_count=1,
        )
        DBService.execute(
            statement.on_duplicate_key_update(vote_count=col(cls.vote_count) + 1)
        )

    @classmethod
    def counts_for_precinct(cls, election_id: int, precinct_id: int) -> dict[int, int]:
        """Candidate ID to vote count; candidates without votes are absent."""
        rows = DBService.execute(
            select(cls.candidate_id, cls.vote_count).where(
                col(cls.election_id) == election_id,
                col(cls.precinct_id) == precinct_id,
            )
        ).all()
        return {candidate_id: count for candidate_id, count in rows}


class PrecinctDeclaration(SQLModel, table=True):
    """A precinct's declared result for one election (UC14)."""

    __tablename__: ClassVar[str] = "precinct_declaration"
    __table_args__ = (
        ForeignKeyConstraint(
            ("election_id", "precinct_id"),
            ("election_precinct.election_id", "election_precinct.precinct_id"),
            ondelete="CASCADE",
        ),
    )

    election_id: int = Field(primary_key=True)
    precinct_id: int = Field(primary_key=True)
    declared_by_user_id: int | None = Field(
        default=None, foreign_key="account.user_id", ondelete="SET NULL"
    )
    declared_at: datetime = Field(sa_type=DATETIME(fsp=6))

    @classmethod
    def get(
        cls, election_id: int, precinct_id: int, *, lock: bool = False
    ) -> PrecinctDeclaration | None:
        query = select(cls).where(
            col(cls.election_id) == election_id,
            col(cls.precinct_id) == precinct_id,
        )
        return DBService.execute(query.with_for_update() if lock else query).first()

    @classmethod
    def declared_precincts(cls, election_id: int) -> set[int]:
        return set(
            DBService.execute(
                select(cls.precinct_id).where(col(cls.election_id) == election_id)
            ).all()
        )

    @classmethod
    def undeclared_count(cls, election_id: int) -> int:
        """Participating precincts in the election that have not declared."""
        return int(
            DBService.execute(
                select(func.count())
                .select_from(ElectionPrecinct)
                .outerjoin(
                    cls,
                    (col(cls.election_id) == col(ElectionPrecinct.election_id))
                    & (col(cls.precinct_id) == col(ElectionPrecinct.precinct_id)),
                )
                .where(
                    col(ElectionPrecinct.election_id) == election_id,
                    col(cls.precinct_id).is_(None),
                )
            ).one()
        )
