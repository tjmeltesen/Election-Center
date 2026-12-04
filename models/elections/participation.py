"""The fact that a voter has voted in an election (UC05 post-condition).

The table deliberately has no timestamp and no reference to a ballot,
race or candidate: it cannot be joined to a selection (UC05-FR01). Rows are
only ever inserted; ``db/initdb.py`` installs triggers rejecting UPDATE and
DELETE so a cast vote cannot be undone.
"""

from __future__ import annotations

from typing import ClassVar

from sqlmodel import Field, ForeignKeyConstraint, Index, SQLModel, col, select

from models.dbservice import DBService


class ElectionParticipation(SQLModel, table=True):
    __tablename__: ClassVar[str] = "election_participation"
    __table_args__ = (
        Index("user_id", "user_id"),
        ForeignKeyConstraint(
            ["election_id"],
            ["election.election_id"],
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        ForeignKeyConstraint(
            ["user_id"], ["account.user_id"], ondelete="CASCADE", onupdate="CASCADE"
        ),
    )

    election_id: int = Field(primary_key=True)
    user_id: int = Field(primary_key=True)

    @classmethod
    def has_voted(cls, election_id: int, user_id: int, *, lock: bool = False) -> bool:
        query = select(cls.user_id).where(
            col(cls.election_id) == election_id, col(cls.user_id) == user_id
        )
        if lock:
            query = query.with_for_update()
        return DBService.execute(query).first() is not None

    @classmethod
    def elections_voted(cls, user_id: int) -> set[int]:
        return set(
            DBService.execute(
                select(cls.election_id).where(col(cls.user_id) == user_id)
            ).all()
        )
