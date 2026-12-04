from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar

from sqlmodel import (
    Field,
    ForeignKeyConstraint,
    SQLModel,
    and_,
    col,
    insert,
    literal,
    select,
    update,
)
from sqlalchemy.dialects.mysql import DATETIME

from models.auditing.audit_action import AuditAction
from models.dbservice import DBService
from models.elections.election import Election
from models.elections.election_eligibility import ElectionEligibility
from models.elections.election_precinct import ElectionPrecinct
from models.precincts.coverage import ZipCoverage
from models.precincts.rules import database_now
from models.precincts.zip_codes import ZipRange
from models.users.account import Account
from models.users.address import Address
from models.users.role import Role

SYSTEM_ACTOR_ID = 0


class EligibilitySnapshot(SQLModel, table=True):
    """Marks that an election's eligible-voter set is fixed (UC01-FR07)."""

    __tablename__: ClassVar[str] = "election_eligibility_snapshot"
    __table_args__ = (
        ForeignKeyConstraint(
            ["election_id"],
            ["election.election_id"],
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
    )

    election_id: int = Field(primary_key=True)
    taken_at: datetime = Field(sa_type=DATETIME(fsp=6))
    voter_count: int = Field(nullable=False)


def _voters() -> Any:
    """Select Voter accounts with their stored address and coverage, locked."""
    return (
        select(
            Account.user_id,
            Account.precinct_id,
            ZipCoverage.precinct_id,
        )
        .select_from(Account)
        .join(Role, col(Role.role_id) == col(Account.role_id))
        .outerjoin(Address, col(Address.user_id) == col(Account.user_id))
        .outerjoin(
            ZipCoverage,
            and_(
                col(ZipCoverage.zip_code) == col(Address.zip_code),
                col(ZipCoverage.zip_plus4) == col(Address.zip_plus4),
            ),
        )
        .where(col(Role.role_name) == "Voter")
    )


def _apply(rows: list[tuple[int, int | None, int | None]], actor_user_id: int) -> int:
    """Store and audit each Voter whose covering precinct differs."""
    from models.auditing.precinct_audit import record_precinct_event

    changed = 0
    for user_id, current, covering in rows:
        if current == covering:
            continue
        DBService.execute(
            update(Account)
            .where(col(Account.user_id) == user_id)
            .values(precinct_id=covering)
            .execution_options(synchronize_session=False)
        )
        record_precinct_event(
            AuditAction.VOTER_PRECINCT_ASSIGNED,
            actor_user_id=actor_user_id,
            affected_user_id=user_id,
            row_id=user_id,
            summary=f"precinct_id: {current or 'unassigned'} -> {covering or 'unassigned'}",
        )
        changed += 1
    return changed


def assign_voter(user_id: int, *, actor_user_id: int) -> int | None:
    """Assign one Voter to the precinct covering their address (UC01-FR06).

    Call inside the transaction that saved the address. Non-Voter accounts are
    left alone: a Poll Manager's precinct is their managed precinct. Returns the
    Voter's precinct, or None when unassigned.
    """
    with DBService.transaction():
        snapshot_started()
        rows = DBService.execute(
            _voters().where(col(Account.user_id) == user_id).with_for_update(of=Account)
        ).all()
        _apply([tuple(row) for row in rows], actor_user_id)
        return rows[0][2] if rows else None


def reassign_range(zip_range: ZipRange, *, actor_user_id: int) -> int:
    """Recompute every Voter whose address falls in a changed coverage range."""
    rows = DBService.execute(
        _voters()
        .where(
            col(Address.zip_code) == zip_range.zip_code,
            col(Address.zip_plus4).between(zip_range.first, zip_range.last),
        )
        .with_for_update(of=Account)
    ).all()
    return _apply([tuple(row) for row in rows], actor_user_id)


def snapshot_started(actor_user_id: int = SYSTEM_ACTOR_ID) -> int:
    """Fix eligibility for every started election lacking a snapshot (step 9).

    Each Approved Voter assigned to a participating precinct is recorded with
    that precinct and their ZIP. Returns the number of snapshots taken.
    """
    taken = 0
    with DBService.transaction():
        now = database_now()
        pending = DBService.execute(
            select(Election.election_id)
            .outerjoin(
                EligibilitySnapshot,
                col(EligibilitySnapshot.election_id) == col(Election.election_id),
            )
            .where(
                col(Election.start_date) <= now,
                col(EligibilitySnapshot.election_id).is_(None),
            )
            .order_by(col(Election.election_id))
        ).all()
        for election_id in pending:
            if _snapshot(election_id, now, actor_user_id):
                taken += 1
    return taken


def _snapshot(election_id: int, now: datetime, actor_user_id: int) -> bool:
    from models.auditing.precinct_audit import record_precinct_event

    DBService.execute(
        select(Election.election_id)
        .where(col(Election.election_id) == election_id)
        .with_for_update()
    )
    if (
        DBService.execute(
            select(EligibilitySnapshot.election_id).where(
                col(EligibilitySnapshot.election_id) == election_id
            )
        ).first()
        is not None
    ):
        return False  # a concurrent request took it while we waited for the lock
    eligible = (
        select(
            literal(election_id),
            Account.user_id,
            Address.zip_code,
            Account.precinct_id,
        )
        .select_from(Account)
        .join(Role, col(Role.role_id) == col(Account.role_id))
        .join(Address, col(Address.user_id) == col(Account.user_id))
        .join(
            ElectionPrecinct,
            and_(
                col(ElectionPrecinct.precinct_id) == col(Account.precinct_id),
                col(ElectionPrecinct.election_id) == election_id,
            ),
        )
        .where(
            col(Role.role_name) == "Voter",
            col(Account.account_status) == "Approved",
            col(Address.zip_code).is_not(None),
        )
    )
    count = DBService.execute(
        insert(ElectionEligibility)
        .prefix_with("IGNORE")
        .from_select(
            ["election_id", "user_id", "zip_at_start", "precinct_id"], eligible
        )
    ).rowcount
    DBService.execute(
        EligibilitySnapshot(election_id=election_id, taken_at=now, voter_count=count)
    )
    record_precinct_event(
        AuditAction.ELIGIBILITY_SNAPSHOT_TAKEN,
        actor_user_id=actor_user_id,
        row_id=election_id,
        result_count=count,
        summary=f"eligible voters: {count}",
    )
    return True


def is_eligible(election_id: int, user_id: int) -> bool:
    """Whether a Voter is in an election's fixed eligible set (for UC05)."""
    snapshot_started()
    return (
        DBService.execute(
            select(ElectionEligibility.user_id).where(
                col(ElectionEligibility.election_id) == election_id,
                col(ElectionEligibility.user_id) == user_id,
            )
        ).first()
        is not None
    )
