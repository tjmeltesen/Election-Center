"""Typed mappings of the existing MySQL schema; no schema changes on startup."""

from __future__ import annotations

from typing import ClassVar, Self

from models.users.user import User
from pydantic import ValidationError, field_validator
from sqlmodel import (
    CheckConstraint,
    col,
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
from services.security import submissionValidation as validation
from services.security.submissionValidation import field_errors


class ElectionEligibilityBase(SQLModel):
    """Validate supplied election eligibility fields."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
        "str_strip_whitespace": True,
    }

    election_id: int = Field(default=None, gt=0)
    user_id: int = Field(default=None, gt=0)
    zip_at_start: str = Field(default=None, min_length=5, max_length=5)
    precinct_id: int | None = Field(default=None, gt=0, le=2_147_483_647)

    @field_validator("zip_at_start")
    @classmethod
    def check_zip(cls, value: str) -> str:
        if not validation.valid_zip(value):
            raise ValueError("ZIP must contain five digits")
        return value


class ElectionEligibility(SQLModel, table=True):
    __tablename__: ClassVar[str] = "election_eligibility"
    __table_args__ = (
        Index("election_id", "election_id"),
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
        Index("precinct_id", "precinct_id"),
        ForeignKeyConstraint(
            ["precinct_id"],
            ["precinct.precinct_id"],
            ondelete="RESTRICT",
            onupdate="CASCADE",
        ),
    )
    election_id: int = Field(primary_key=True)
    user_id: int = Field(primary_key=True)
    zip_at_start: str = Field(max_length=5, nullable=False)
    # Precinct assignment captured by the UC01 election-start snapshot.
    precinct_id: int | None = Field(default=None)

    @classmethod
    def get_eligible_voters(cls, election_id: int) -> list[Self]:
        return list(
            DBService.execute(
                select(cls).where(col(cls.election_id) == election_id)
            ).all()
        )

    @classmethod
    def create(cls, **values: object) -> Self:
        """Validate election/account IDs and ZIP, then insert an eligibility row.

        Returns the stored row. Raises ValueError for invalid inputs; database
        constraints enforce foreign keys and uniqueness of the election/user pair.
        """
        missing = {
            field: "Field required"
            for field in ("election_id", "user_id", "zip_at_start")
            if field not in values
        }
        if missing:
            raise ValueError(missing)
        try:
            submitted = ElectionEligibilityBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        record = cls(**submitted.model_dump())
        DBService.execute(record)
        return record

    def update(self, **values: object) -> None:
        """Save a supplied ZIP correction for this election/account pair.

        Omitting zip_at_start makes no change. Election and account IDs cannot be
        changed through this method; leading ZIP zeroes are preserved.

        Raises:
            ValueError: Original IDs are not positive, ZIP is invalid, or the
                eligibility row no longer exists.
        """
        if (
            self.election_id is None
            or self.user_id is None
            or self.election_id <= 0
            or self.user_id <= 0
        ):
            raise ValueError("An existing election eligibility row is required")
        forbidden = {
            field: "Extra inputs are not permitted"
            # The snapshot precinct is fixed at election start (UC01-FR07).
            for field in ("election_id", "user_id", "precinct_id")
            if field in values
        }
        if forbidden:
            raise ValueError(forbidden)
        try:
            submitted = ElectionEligibilityBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        changes = submitted.model_dump(exclude_unset=True)
        if not changes:
            return
        result = DBService.execute(
            update(type(self))
            .where(
                col(type(self).election_id) == self.election_id,
                col(type(self).user_id) == self.user_id,
            )
            .values(**changes)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount == 0:
            raise ValueError("Election eligibility does not exist")
        self.sqlmodel_update(changes)
