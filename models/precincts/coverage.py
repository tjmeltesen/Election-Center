"""ZIP+4 coverage table; each code belongs to at most one precinct (UC01-FR02)."""

from __future__ import annotations

from http import HTTPStatus
from typing import Any, ClassVar

from sqlalchemy.exc import IntegrityError
from sqlmodel import (
    Field,
    ForeignKeyConstraint,
    Index,
    SQLModel,
    col,
    delete,
    insert,
    select,
)

from models.auditing.audit_action import AuditAction
from models.dbservice import DBService
from models.geographic.precinct import Precinct
from models.precincts.errors import PrecinctError
from models.precincts.rules import (
    lock_precinct,
    require_administrator,
    require_unfrozen,
)
from models.precincts.zip_codes import ZipRange, compress

MAX_RANGE = 10_000


class ZipCoverage(SQLModel, table=True):
    """A single covered ZIP+4; the composite primary key forbids overlap."""

    __tablename__: ClassVar[str] = "precinct_zip_coverage"
    __table_args__ = (
        Index("ix_zip_coverage_precinct", "precinct_id", "zip", "zip_plus4"),
        ForeignKeyConstraint(
            ["precinct_id"],
            ["precinct.precinct_id"],
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
    )

    zip_code: str = Field(
        primary_key=True, max_length=5, sa_column_kwargs={"name": "zip"}
    )
    zip_plus4: str = Field(primary_key=True, max_length=4)
    precinct_id: int = Field(nullable=False)

    @classmethod
    def covering_precinct(
        cls, zip_code: str | None, zip_plus4: str | None
    ) -> int | None:
        """Return the precinct covering a ZIP+4, or None when uncovered."""
        if not zip_code or not zip_plus4:
            return None
        return DBService.execute(
            select(cls.precinct_id).where(
                col(cls.zip_code) == zip_code, col(cls.zip_plus4) == zip_plus4
            )
        ).first()

    @classmethod
    def ranges_for(cls, precinct_id: int) -> list[ZipRange]:
        rows = DBService.execute(
            select(cls.zip_code, cls.zip_plus4).where(
                col(cls.precinct_id) == precinct_id
            )
        ).all()
        return compress([(row[0], row[1]) for row in rows])

    @classmethod
    def count_for(cls, precinct_id: int) -> int:
        return len(
            DBService.execute(
                select(cls.zip_plus4).where(col(cls.precinct_id) == precinct_id)
            ).all()
        )

    @classmethod
    def add(cls, precinct_id: int, zip_range: ZipRange, *, actor_user_id: int) -> int:
        """Cover a code or range, then reassign the voters living there.

        Rejects the whole request, saving nothing, when any code is covered by
        another precinct (UC01-A2) or the precinct is frozen (UC01-A5). Codes
        this precinct already covers are left as they are. Returns the number
        of newly covered codes.
        """
        from models.auditing.precinct_audit import record_precinct_event
        from models.precincts.assignment import reassign_range, snapshot_started

        if zip_range.size > MAX_RANGE:
            raise PrecinctError({"zip_end": "A range may cover at most 10,000 codes"})
        try:
            with DBService.transaction():
                require_administrator(actor_user_id)
                lock_precinct(precinct_id)
                require_unfrozen(precinct_id)
                snapshot_started()
                existing = DBService.execute(
                    select(cls.zip_plus4, cls.precinct_id)
                    .where(*cls._within(zip_range))
                    .with_for_update()
                ).all()
                conflicts = sorted({row[1] for row in existing} - {precinct_id})
                if conflicts:
                    raise cls._conflict(conflicts)
                owned = {row[0] for row in existing}
                new = [code for code in zip_range.codes() if code not in owned]
                if not new:
                    return 0
                DBService.execute(
                    insert(cls).values(
                        [
                            {
                                "zip_code": zip_range.zip_code,
                                "zip_plus4": code,
                                "precinct_id": precinct_id,
                            }
                            for code in new
                        ]
                    )
                )
                record_precinct_event(
                    AuditAction.PRECINCT_COVERAGE_ADDED,
                    actor_user_id=actor_user_id,
                    row_id=precinct_id,
                    summary=f"{zip_range} ({len(new)} codes)",
                )
                reassign_range(zip_range, actor_user_id=actor_user_id)
        except IntegrityError as error:
            # A concurrent request covered one of these codes first.
            if getattr(error.orig, "args", (None,))[0] == 1062:
                raise PrecinctError(
                    {
                        "zip_start": "Another precinct covered one of these codes. Reload and try again."
                    },
                    HTTPStatus.CONFLICT,
                ) from None
            raise
        return len(new)

    @classmethod
    def remove(
        cls, precinct_id: int, zip_range: ZipRange, *, actor_user_id: int
    ) -> int:
        """Stop covering codes; voters there become unassigned (UC01-A3)."""
        from models.auditing.precinct_audit import record_precinct_event
        from models.precincts.assignment import reassign_range, snapshot_started

        with DBService.transaction():
            require_administrator(actor_user_id)
            lock_precinct(precinct_id)
            require_unfrozen(precinct_id)
            snapshot_started()
            removed = DBService.execute(
                delete(cls).where(
                    *cls._within(zip_range), col(cls.precinct_id) == precinct_id
                )
            ).rowcount
            if not removed:
                raise PrecinctError(
                    {"zip_start": "This precinct does not cover those codes"}
                )
            record_precinct_event(
                AuditAction.PRECINCT_COVERAGE_REMOVED,
                actor_user_id=actor_user_id,
                row_id=precinct_id,
                summary=f"{zip_range} ({removed} codes)",
            )
            reassign_range(zip_range, actor_user_id=actor_user_id)
        return int(removed)

    @classmethod
    def _within(cls, zip_range: ZipRange) -> tuple[Any, ...]:
        return (
            col(cls.zip_code) == zip_range.zip_code,
            col(cls.zip_plus4).between(zip_range.first, zip_range.last),
        )

    @staticmethod
    def _conflict(precinct_ids: list[int]) -> PrecinctError:
        names = DBService.execute(
            select(Precinct.precinct_name)
            .where(col(Precinct.precinct_id).in_(precinct_ids))
            .order_by(col(Precinct.precinct_name))
        ).all()
        return PrecinctError(
            {"zip_start": "Already covered by another precinct: " + ", ".join(names)},
            HTTPStatus.CONFLICT,
        )
