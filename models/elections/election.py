"""Typed mappings of the existing MySQL schema; no schema changes on startup."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import threading
from typing import ClassVar, Self

from pydantic import NaiveDatetime, ValidationError, field_validator, model_validator
from sqlalchemy.exc import IntegrityError
from sqlmodel import Field, SQLModel, col, delete, func, select, update

from models.dbservice import DBService
from services.security.submissionValidation import field_errors
from services.timezones import central_to_utc


def like_contains(text: str) -> str:
    """Escape LIKE wildcards so filters match literally."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


# only admins change setup, staff can view it
ELECTION_MANAGE_ROLES = {"Administrator"}
ELECTION_VIEW_ROLES = {"Administrator", "Poll Manager"}

# in order; setup is only editable while Scheduled
ELECTION_STATUS_CLOSED = "Closed"
ELECTION_STATUS_DECLARED = "Declared"
ELECTION_STATUSES = (
    "Scheduled",
    "Open",
    ELECTION_STATUS_CLOSED,
    ELECTION_STATUS_DECLARED,
)
ELECTION_EDITABLE_STATUSES = ("Scheduled",)

# set after a commit that may move an election's status or its next start/end time
STATUS_CLOCK_CHANGED = threading.Event()


class ElectionBase(SQLModel):
    """Validate supplied election fields."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
        "str_strip_whitespace": True,
    }

    name: str = Field(default=None, min_length=1, max_length=255)
    start_date: NaiveDatetime = Field(default=None)
    end_date: NaiveDatetime = Field(default=None)
    election_status: str = Field(default="Scheduled")
    created_by: int | None = Field(default=None, gt=0, le=2_147_483_647)

    @field_validator("election_status")
    @classmethod
    def check_status(cls, value: str) -> str:
        if value not in ELECTION_STATUSES:
            raise ValueError("Unsupported election status")
        return value

    @field_validator("start_date", "end_date")
    @classmethod
    def check_timestamp_precision(cls, value: datetime) -> datetime:
        """Match the election table's whole-second timestamps."""
        if value.microsecond:
            raise ValueError("Election timestamps must use whole seconds")
        return value

    @model_validator(mode="after")
    def check_voting_window(self) -> Self:
        if (
            self.start_date is not None
            and self.end_date is not None
            and self.end_date <= self.start_date
        ):
            raise ValueError("Election end must be after its start")
        return self


class Election(SQLModel, table=True):
    __tablename__: ClassVar[str] = "election"
    election_id: int = Field(default=None, primary_key=True)
    name: str = Field(max_length=255, nullable=False)
    start_date: NaiveDatetime = Field(nullable=False)
    end_date: NaiveDatetime = Field(nullable=False)
    election_status: str = Field(
        default="Scheduled",
        max_length=50,
        sa_column_kwargs={"server_default": "Scheduled"},
    )
    created_by: int | None = Field(default=None, foreign_key="account.user_id")

    @classmethod
    def declare_results(cls, election_id: int) -> bool:
        """Publish election-wide results after an authorized declaration."""
        result = DBService.execute(
            update(cls)
            .where(
                col(cls.election_id) == election_id,
                col(cls.end_date) <= func.utc_timestamp(6),
                col(cls.election_status) != ELECTION_STATUS_DECLARED,
            )
            .values(election_status=ELECTION_STATUS_DECLARED)
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1

    @classmethod
    def refresh_statuses(cls, election_id: int | None = None) -> None:
        """Apply start and end times to election statuses.

        Scheduled becomes Open at the start time; Scheduled or Open becomes
        Closed at the end time. Declared is never changed. Wakes the clock
        watcher after commit because the next start or end time may have changed.
        """
        now = func.utc_timestamp(6)
        steps = (
            (("Scheduled", "Open"), col(cls.end_date) <= now, "Closed"),
            (("Scheduled",), col(cls.start_date) <= now, "Open"),
        )
        with DBService.transaction():
            for current, condition, new_status in steps:
                query = update(cls).where(
                    col(cls.election_status).in_(current), condition
                )
                if election_id is not None:
                    query = query.where(col(cls.election_id) == election_id)
                DBService.execute(
                    query.values(election_status=new_status).execution_options(
                        synchronize_session=False
                    )
                )
            DBService.after_commit(STATUS_CLOCK_CHANGED.set)

    @classmethod
    def seconds_until_next_change(cls) -> float | None:
        """Seconds until an unfinished election next starts or ends, or None."""
        now = DBService.execute(select(func.utc_timestamp(6))).one()
        starts = DBService.execute(
            select(func.min(cls.start_date)).where(
                col(cls.election_status) == "Scheduled",
                col(cls.start_date) > now,
            )
        ).one()
        ends = DBService.execute(
            select(func.min(cls.end_date)).where(
                col(cls.election_status).in_(("Scheduled", "Open")),
                col(cls.end_date) > now,
            )
        ).one()
        upcoming = [moment for moment in (starts, ends) if moment is not None]
        return (min(upcoming) - now).total_seconds() if upcoming else None

    @classmethod
    def get_by_id(cls, election_id: int) -> Self | None:
        """Get an election by id, or None."""
        return DBService.execute(
            select(cls).where(col(cls.election_id) == election_id)
        ).first()

    @classmethod
    def get_by_name(cls, name: str) -> Self | None:
        """Get an election by exact title, or None."""
        return DBService.execute(select(cls).where(col(cls.name) == name)).first()

    @classmethod
    def get_filtered(
        cls,
        status: str | None = None,
        polling_date: date | None = None,
        title: str | None = None,
        *,
        central_date: bool = False,
    ) -> list[Self]:
        """Elections matching the optional filters, newest first (title is a contains match)."""
        query = select(cls).order_by(col(cls.start_date).desc(), col(cls.name))
        if status is not None:
            query = query.where(col(cls.election_status) == status)
        if polling_date is not None:
            if central_date:
                midnight = datetime.combine(polling_date, datetime.min.time())
                query = query.where(col(cls.start_date) >= central_to_utc(midnight))
                if polling_date < date.max:
                    query = query.where(
                        col(cls.start_date)
                        < central_to_utc(midnight + timedelta(days=1))
                    )
            else:
                query = query.where(func.date(cls.start_date) == polling_date)
        if title is not None:
            query = query.where(col(cls.name).like(like_contains(title), escape="\\"))
        return list(DBService.execute(query).all())

    @classmethod
    def has_retained_ballot(cls, election_id: int) -> bool:
        """True if any ballot is kept for this election (no row locks)."""
        from models.elections.ballot import Ballot

        return (
            DBService.execute(
                select(Ballot.ballot_id)
                .where(col(Ballot.election_id) == election_id)
                .limit(1)
            ).first()
            is not None
        )

    @classmethod
    def create(cls, **values: object) -> Self:
        """Validate name and UTC voting dates, insert, and return the election.

        Raises ValueError with field messages if ElectionBase validation fails.
        DBService handles the transaction and generated election_id.
        """
        missing = {
            field: "Field required"
            for field in ("name", "start_date", "end_date")
            if field not in values
        }
        if missing:
            raise ValueError(missing)
        try:
            submitted = ElectionBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        record = cls(**submitted.model_dump())
        with DBService.transaction():
            DBService.execute(record)
            cls.refresh_statuses(record.election_id)
        return record

    def update(self, **values: object) -> None:
        """Save supplied name/date changes after validating the complete window.

        Locks the stored election while merging dates so a partial date change
        cannot create an invalid window. Omitted fields remain unchanged.

        Raises:
            ValueError: No positive election_id exists, the row is missing, or
                the submitted changes or resulting voting window are invalid.
        """
        from models.elections.guards import (
            database_utc_now,
            lock_election,
            retained_ballot_exists,
        )

        if self.election_id is None or self.election_id <= 0:
            raise ValueError("An existing election is required")
        if "created_by" in values:
            raise ValueError({"created_by": "Extra inputs are not permitted"})
        try:
            submitted = ElectionBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        changes = submitted.model_dump(exclude_unset=True)
        if not changes:
            return
        with DBService.transaction():
            previous = lock_election(self.election_id)
            try:
                complete = ElectionBase.model_validate(
                    {
                        **previous.model_dump(include=set(ElectionBase.model_fields)),
                        **changes,
                    }
                )
            except ValidationError as error:
                raise ValueError(field_errors(error)) from None
            if any(
                getattr(previous, field) != value for field, value in changes.items()
            ) and retained_ballot_exists(self.election_id):
                now = database_utc_now()
                if previous.start_date <= now:
                    raise ValueError(
                        "This election has started; ballot identity and window are frozen"
                    )
                if complete.start_date <= now:
                    raise ValueError(
                        "An election with retained ballots must start in the future"
                    )
            DBService.execute(
                update(type(self))
                .where(col(type(self).election_id) == self.election_id)
                .values(**changes)
                .execution_options(synchronize_session=False)
            )
            type(self).refresh_statuses(self.election_id)
        self.sqlmodel_update(complete.model_dump())

    def remove(self) -> None:
        """Delete an election unless retained ballots or other records depend on it."""
        from models.elections.guards import lock_election, retained_ballot_exists

        if self.election_id is None or self.election_id <= 0:
            raise ValueError("An existing election is required")
        try:
            with DBService.transaction():
                lock_election(self.election_id)
                if retained_ballot_exists(self.election_id):
                    raise ValueError(
                        "This election has retained ballots and cannot be deleted"
                    )
                DBService.execute(
                    delete(type(self)).where(
                        col(type(self).election_id) == self.election_id
                    )
                )
        except IntegrityError as error:
            if getattr(error.orig, "args", (None,))[0] == 1451:
                raise ValueError("This election still has dependent records") from None
            raise
