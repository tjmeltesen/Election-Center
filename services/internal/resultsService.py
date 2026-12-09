"""UC14 precinct declarations by Poll Managers and UC15 publication."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlmodel import col, select

from models.auditing.audit_action import AuditAction
from models.auditing.precinct_audit import record_precinct_event
from models.dbservice import DBService
from models.elections import guards
from models.elections.candidate import Candidate
from models.elections.election import ELECTION_STATUS_DECLARED, Election
from models.elections.election_eligibility import ElectionEligibility
from models.elections.race import Race
from models.elections.race_applicability import RaceApplicability
from models.elections.results import PrecinctDeclaration, PrecinctTally
from models.geographic.precinct import Precinct
from models.users.user import User
from services.external.gmail import GmailService
from services.external.messaging.components.base import Email
from services.logger import get_logger

logger = get_logger(__name__)

AWAITING = "Awaiting declaration"
DECLARED = "Declared"
POLLING = "Polling not closed"
NOT_CLOSED = "Results can be declared once polling closes."
ALREADY_DECLARED = "This precinct has already been declared."


@dataclass(frozen=True)
class DeclarationRow:
    election: Election
    precinct: Precinct
    status: str


@dataclass
class PrecinctResults:
    election: Election
    precinct: Precinct
    status: str
    declared_at: datetime | None = None
    races: list[tuple[str, list[tuple[str, int]]]] = field(default_factory=list)
    remaining_precincts: int | None = None


def _status(
    election: Election, declared: set[tuple[int, int]], precinct_id: int, now: datetime
) -> str:
    if (election.election_id, precinct_id) in declared:
        return DECLARED
    return AWAITING if now >= election.end_date else POLLING


def list_declarations(actor_user_id: int) -> list[DeclarationRow]:
    """Precincts the actor may declare: a manager's own, or all for an admin."""
    with DBService.transaction():
        role = guards.role_for(actor_user_id, lock=False)
        pairs = guards.participating_pairs(
            manager_id=actor_user_id if role == "Poll Manager" else None
        )
        declared = {
            (row.election_id, row.precinct_id)
            for row in DBService.execute(select(PrecinctDeclaration)).all()
        }
        now = guards.database_utc_now()
        rows = [
            DeclarationRow(
                election,
                precinct,
                _status(election, declared, precinct.precinct_id, now),
            )
            for election, precinct in pairs
        ]
    return sorted(
        rows,
        key=lambda row: (
            row.status != AWAITING,
            -row.election.end_date.timestamp(),
            row.precinct.precinct_name,
        ),
    )


def precinct_results(
    actor_user_id: int, election_id: int, precinct_id: int
) -> PrecinctResults:
    """The precinct's counts, available to its manager only after polling closes."""
    with DBService.transaction():
        election, precinct = guards.require_authorized_pair(
            actor_user_id, election_id, precinct_id, lock=False
        )
        if guards.database_utc_now() < election.end_date:
            raise guards.BallotConflictError(NOT_CLOSED)
        declaration = PrecinctDeclaration.get(election_id, precinct_id)
        counts = PrecinctTally.counts_for_precinct(election_id, precinct_id)
        races = []
        for link in RaceApplicability.list_for_precinct(election_id, precinct_id):
            race = Race.require_by_id(link.race_id)
            candidates = [
                (candidate.name, counts.get(candidate.candidate_id, 0))
                for candidate in Candidate.list_for_race(race)
            ]
            races.append((race.name, candidates))
        return PrecinctResults(
            election=election,
            precinct=precinct,
            status=DECLARED if declaration else AWAITING,
            declared_at=declaration.declared_at if declaration else None,
            races=races,
            remaining_precincts=(
                PrecinctDeclaration.undeclared_count(election_id)
                if declaration
                else None
            ),
        )


def declare_precinct(actor_user_id: int, election_id: int, precinct_id: int) -> bool:
    """Declare one precinct once; publish the election when the last one declares.

    Returns True when this declaration published the election's results.
    """
    with DBService.transaction():
        election, _ = guards.require_authorized_pair(
            actor_user_id, election_id, precinct_id, lock=True
        )
        now = guards.database_utc_now()
        if now < election.end_date:
            raise guards.BallotConflictError(NOT_CLOSED)
        if PrecinctDeclaration.get(election_id, precinct_id, lock=True) is not None:
            raise guards.BallotConflictError(ALREADY_DECLARED)
        DBService.execute(
            PrecinctDeclaration(
                election_id=election_id,
                precinct_id=precinct_id,
                declared_by_user_id=actor_user_id,
                declared_at=now,
            )
        )
        record_precinct_event(
            AuditAction.PRECINCT_RESULTS_DECLARED,
            actor_user_id=actor_user_id,
            row_id=precinct_id,
            summary=f"election_id: {election_id}",
        )
        published = PrecinctDeclaration.undeclared_count(
            election_id
        ) == 0 and Election.declare_results(election_id)
        if published:
            record_precinct_event(
                AuditAction.ELECTION_RESULTS_DECLARED,
                actor_user_id=actor_user_id,
                row_id=election_id,
                summary=f"status: {ELECTION_STATUS_DECLARED}",
            )
            DBService.after_commit(lambda: _notify_safely(election_id))
    return published


def election_totals(election_id: int) -> list[tuple[str, list[tuple[str, int]]]]:
    """Election-wide totals per race, most votes first."""
    rows = DBService.execute(
        select(Race, Candidate)
        .join(Candidate, col(Candidate.race_id) == col(Race.race_id))
        .where(col(Race.election_id) == election_id)
        .order_by(
            col(Race.display_order),
            col(Race.race_id),
            col(Candidate.vote_count).desc(),
            col(Candidate.candidate_id),
        )
    ).all()
    races: dict[int, tuple[str, list[tuple[str, int]]]] = {}
    for race, candidate in rows:
        races.setdefault(race.race_id, (race.name, []))[1].append(
            (candidate.name, candidate.vote_count)
        )
    return list(races.values())


def _notify_safely(election_id: int) -> None:
    """A committed declaration stands even if notification fails."""
    try:
        notify_results(election_id)
    except Exception:
        logger.exception("Results notification failed: election_id=%s", election_id)


def notify_results(election_id: int) -> None:
    """Email eligible voters once the election's results are published."""
    election = Election.get_by_id(election_id)
    if election is None:
        return
    body = "\n\n".join(
        f"{race}:\n" + "\n".join(f"  {name}: {votes} votes" for name, votes in rows)
        for race, rows in election_totals(election_id)
    )
    service = GmailService()
    for eligible in ElectionEligibility.get_eligible_voters(election_id):
        user = User.get_by_id(eligible.user_id)
        if user is None:
            continue
        try:
            service.send_email(
                Email.build_email(
                    to=user.email,
                    subject=f"Results declared: {election.name}",
                    body=f"Results for {election.name} are now available.\n\n{body}",
                )
            )
        except Exception:
            logger.exception("Results email failed: election_id=%s", election_id)
