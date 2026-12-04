from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from http import HTTPStatus
from typing import Mapping

from pydantic import ValidationError
from sqlmodel import col, select

from models import ballot_aggregation as store
from models.auditing.audit_action import AuditAction
from models.auditing.precinct_audit import record_precinct_event
from models.ballot_aggregation import BallotError
from models.dbservice import DBService
from models.elections.ballot import Ballot, BallotSnapshot, BallotStatus
from models.elections.candidate import Candidate
from models.elections.election import Election
from models.elections.election_eligibility import ElectionEligibility
from models.elections.participation import ElectionParticipation
from models.geographic.precinct import Precinct
from models.precincts import snapshot_started
from services.internal import ballotService

ABSTAIN = "abstain"
RACE_PREFIX = "race_"
ALREADY_VOTED = "You have already voted in this election."
UNAVAILABLE = "This ballot is not open for voting right now."


class VotingError(Exception):
    """A safe message and HTTP status; it never echoes a selection."""

    def __init__(self, message: str, status: HTTPStatus) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


class VoterBallotState(StrEnum):
    OPEN = "Open"
    VOTED = "Voted"
    NOT_OPEN = "Not open"
    CLOSED = "Closed"


@dataclass(frozen=True)
class VoterElection:
    election_id: int
    name: str
    start_date: datetime
    end_date: datetime
    precinct_name: str
    state: VoterBallotState


@dataclass(frozen=True)
class OpenBallot:
    snapshot: BallotSnapshot
    revision: int


def _eligibility(user_id: int, election_id: int, *, lock: bool = False) -> int:
    """Return the snapshot precinct for an eligible voter, else raise 404."""
    query = select(ElectionEligibility.precinct_id).where(
        col(ElectionEligibility.election_id) == election_id,
        col(ElectionEligibility.user_id) == user_id,
    )
    precinct_id = DBService.execute(query.with_for_update() if lock else query).first()
    if precinct_id is None:
        raise VotingError(
            "You are not eligible to vote in this election.", HTTPStatus.NOT_FOUND
        )
    return int(precinct_id)


def _view(election_id: int, precinct_id: int) -> ballotService.BallotView:
    election, precinct = store.read_pair(election_id, precinct_id)
    return ballotService.load_ballot(election, precinct, lock=False)


def _is_open(view: ballotService.BallotView) -> bool:
    return (
        view.ballot is not None
        and view.snapshot is not None
        and not view.outdated
        and view.status == BallotStatus.ACTIVE
    )


def voter_elections(user_id: int) -> list[VoterElection]:
    """Elections in which this Voter is eligible, with their ballot state."""
    snapshot_started()
    rows = DBService.execute(
        select(Election, Precinct)
        .join(
            ElectionEligibility,
            col(ElectionEligibility.election_id) == col(Election.election_id),
        )
        .join(
            Precinct, col(Precinct.precinct_id) == col(ElectionEligibility.precinct_id)
        )
        .where(col(ElectionEligibility.user_id) == user_id)
        .order_by(col(Election.end_date).desc(), col(Election.election_id))
    ).all()
    voted = ElectionParticipation.elections_voted(user_id)
    result = []
    for election, precinct in rows:
        if election.election_id in voted:
            state = VoterBallotState.VOTED
        else:
            try:
                view = _view(election.election_id, precinct.precinct_id)
            except BallotError:
                view = None
            if view is not None and _is_open(view):
                state = VoterBallotState.OPEN
            elif view is not None and view.checked_at >= election.end_date:
                state = VoterBallotState.CLOSED
            else:
                state = VoterBallotState.NOT_OPEN
        result.append(
            VoterElection(
                election.election_id,
                election.name,
                election.start_date,
                election.end_date,
                precinct.precinct_name,
                state,
            )
        )
    return result


def open_ballot(user_id: int, election_id: int) -> OpenBallot:
    """The voter's precinct ballot, if they may vote on it now (UC05 step 11)."""
    snapshot_started()
    precinct_id = _eligibility(user_id, election_id)
    if ElectionParticipation.has_voted(election_id, user_id):
        raise VotingError(ALREADY_VOTED, HTTPStatus.CONFLICT)  # UC05-A1
    try:
        view = _view(election_id, precinct_id)
    except BallotError:
        raise VotingError(UNAVAILABLE, HTTPStatus.CONFLICT) from None
    if not _is_open(view):
        raise VotingError(UNAVAILABLE, HTTPStatus.CONFLICT)
    assert view.ballot is not None and view.snapshot is not None
    return OpenBallot(view.snapshot, view.ballot.revision)


def read_selections(
    snapshot: BallotSnapshot, form: Mapping[str, object]
) -> dict[int, int | None]:
    """Map every ballot race to one of its candidates or to None (abstain).

    Each race must be answered exactly once, with a candidate from that race or
    an explicit abstention; anything else rejects the whole ballot (UC05-A2).
    """
    races = {race.race_id: race for race in snapshot.races}
    submitted = {
        key: value for key, value in form.items() if key.startswith(RACE_PREFIX)
    }
    expected = {f"{RACE_PREFIX}{race_id}" for race_id in races}
    if set(submitted) - expected:
        raise VotingError(
            "Your ballot did not match the races on it. Reload and try again.",
            HTTPStatus.BAD_REQUEST,
        )
    if expected - set(submitted):
        raise VotingError(
            "Choose a candidate or leave the race blank in every race.",
            HTTPStatus.BAD_REQUEST,
        )
    selections: dict[int, int | None] = {}
    for race_id, race in races.items():
        value = submitted[f"{RACE_PREFIX}{race_id}"]
        if not isinstance(value, str):
            raise VotingError(
                "Select at most one candidate in each race.", HTTPStatus.BAD_REQUEST
            )
        if value == ABSTAIN:
            selections[race_id] = None
            continue
        allowed = {candidate.candidate_id for candidate in race.candidates}
        if not (value.isascii() and value.isdecimal()) or int(value) not in allowed:
            raise VotingError(
                "Your ballot contained an invalid selection. Reload and try again.",
                HTTPStatus.BAD_REQUEST,
            )
        selections[race_id] = int(value)
    return selections


def cast_vote(
    user_id: int, election_id: int, revision: int, form: Mapping[str, object]
) -> None:
    """Cast the voter's ballot atomically; returns nothing about the vote.

    The ballot is locked and rechecked as Active (UC03-FR06), the voter's
    eligibility row is locked so a repeated submission waits and then fails
    as already voted, and every count, the participation row and the audit
    commit together or not at all.
    """
    snapshot_started()
    with DBService.transaction():
        precinct_id = _eligibility(user_id, election_id)
        try:
            available = ballotService.require_available_ballot(election_id, precinct_id)
        except BallotError:
            raise VotingError(UNAVAILABLE, HTTPStatus.CONFLICT) from None
        _eligibility(user_id, election_id, lock=True)
        if ElectionParticipation.has_voted(election_id, user_id, lock=True):
            raise VotingError(ALREADY_VOTED, HTTPStatus.CONFLICT)
        if available.revision != revision:
            raise VotingError(
                "This ballot changed while you were voting. Review it again.",
                HTTPStatus.CONFLICT,
            )
        stored = DBService.execute(
            select(Ballot.snapshot).where(col(Ballot.ballot_id) == available.ballot_id)
        ).one()
        try:
            snapshot = BallotSnapshot.model_validate(stored)
        except ValidationError:
            raise VotingError(UNAVAILABLE, HTTPStatus.CONFLICT) from None
        selections = read_selections(snapshot, form)
        # Increment in a fixed order so the statement sequence does not mirror
        # the order of the voter's choices.
        for candidate_id in sorted(c for c in selections.values() if c is not None):
            Candidate.increment_vote_count(candidate_id)
        DBService.execute(
            ElectionParticipation(election_id=election_id, user_id=user_id)
        )
        # UC05-FR03: the audit records the voter voted, never the counts changed.
        record_precinct_event(
            AuditAction.VOTE_CAST,
            actor_user_id=user_id,
            affected_user_id=user_id,
            row_id=election_id,
            summary="ballot cast",
        )
