"""Ballot table mapping, inputs, snapshots, and assembled reads."""

from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Self

from pydantic import (
    NaiveDatetime,
    PositiveInt,
    StringConstraints,
    field_validator,
    model_validator,
)
from sqlalchemy.dialects.mysql import DATETIME
from sqlmodel import (
    JSON,
    CheckConstraint,
    Field,
    ForeignKeyConstraint,
    Relationship,
    SQLModel,
    UniqueConstraint,
)

if TYPE_CHECKING:
    from models.elections.election_precinct import ElectionPrecinct

Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
]
DisplayOrder = Annotated[int, Field(ge=0)]


class BallotBase(SQLModel):
    """Validate supplied ballot fields."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
    }

    election_id: int = Field(default=None, gt=0, le=2_147_483_647)
    precinct_id: int = Field(default=None, gt=0, le=2_147_483_647)
    revision: int = Field(default=1, gt=0, le=2_147_483_647)
    snapshot: dict[str, Any] = Field(default=None)
    activation_start: NaiveDatetime | None = None
    activation_end: NaiveDatetime | None = None


class Ballot(SQLModel, table=True):
    """One current ballot per participating election/precinct pair."""

    __tablename__: ClassVar[str] = "ballot"
    __table_args__ = (
        UniqueConstraint("election_id", "precinct_id"),
        ForeignKeyConstraint(
            ("election_id", "precinct_id"),
            ("election_precinct.election_id", "election_precinct.precinct_id"),
            ondelete="RESTRICT",
        ),
        CheckConstraint("revision > 0"),
        CheckConstraint(
            "(activation_start IS NULL AND activation_end IS NULL) OR "
            "(activation_start IS NOT NULL AND activation_end IS NOT NULL "
            "AND activation_start < activation_end)"
        ),
    )

    ballot_id: int = Field(default=None, primary_key=True)
    election_id: int
    precinct_id: int
    revision: int = Field(default=1, sa_column_kwargs={"server_default": "1"})
    snapshot: dict[str, Any] = Field(sa_type=JSON)
    activation_start: NaiveDatetime | None = Field(
        default=None, sa_type=DATETIME(fsp=6)
    )
    activation_end: NaiveDatetime | None = Field(default=None, sa_type=DATETIME(fsp=6))

    participation: "ElectionPrecinct" = Relationship()


class BallotCandidate(SQLModel):
    """Candidate data captured in display order."""

    candidate_id: PositiveInt
    name: Name
    display_order: DisplayOrder


class BallotRace(SQLModel):
    """Voter-facing race data and its ordered candidates."""

    race_id: PositiveInt
    name: Name
    display_order: DisplayOrder
    candidates: list[BallotCandidate] = Field(min_length=1)


class BallotSnapshot(SQLModel):
    """Canonical voter-facing definition and election schedule inputs."""

    election_id: PositiveInt
    election_name: Name
    precinct_id: PositiveInt
    precinct_name: Name
    election_start: NaiveDatetime
    election_end: NaiveDatetime
    # Keep the UTC marker in the saved snapshot format for existing digests.
    scheduling_timezone: str
    races: list[BallotRace] = Field(min_length=1)


class BallotApproval(SQLModel):
    """An explicitly confirmed preview and the proposed UTC interval."""

    model_config = {"extra": "forbid", "hide_input_in_errors": True}
    expected_revision: int = Field(gt=0)
    local_start: NaiveDatetime
    local_end: NaiveDatetime
    proof: str = Field(min_length=1, max_length=512, repr=False, exclude=True)
    confirmed: bool

    @field_validator("local_start", "local_end", mode="before")
    @classmethod
    def parse_local_datetime(cls, value: object) -> datetime:
        """Parse a UTC wall time from an HTML datetime-local field."""
        if isinstance(value, datetime):
            return value
        if isinstance(value, str) and "T" in value:
            try:
                return datetime.fromisoformat(value)
            except ValueError:
                pass
        raise ValueError("Enter a date and time")

    @model_validator(mode="after")
    def validate_interval(self) -> Self:
        """Require the proposed UTC cutoff to follow opening."""
        if self.local_end <= self.local_start:
            raise ValueError("The cutoff must be after the opening time")
        return self


class BallotStatus(StrEnum):
    DRAFT = "Draft"
    PENDING = "Pending"
    ACTIVE = "Active"
    INACTIVE = "Inactive"


def effective_status(
    now: datetime,
    *,
    election_start: datetime,
    election_end: datetime,
    opening: datetime | None,
    cutoff: datetime | None,
) -> BallotStatus:
    if now >= election_end or (cutoff is not None and now >= cutoff):
        return BallotStatus.INACTIVE
    if opening is None or cutoff is None:
        return BallotStatus.DRAFT
    if now < max(election_start, opening):
        return BallotStatus.PENDING
    return BallotStatus.ACTIVE
