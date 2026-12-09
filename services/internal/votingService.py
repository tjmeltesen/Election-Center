from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from http import HTTPStatus
from typing import Any, Mapping

from sqlmodel import col, select

from models.auditing.audit_action import AuditAction
from models.auditing.precinct_audit import record_precinct_event
from models.dbservice import DBService
from models.elections import guards
from models.elections.ballot import Ballot, getBallot, getRaces
from models.elections.candidate import Candidate
from models.elections.results import PrecinctTally
from models.elections.election import Election
from models.elections.election_eligibility import ElectionEligibility
from models.elections.participation import ElectionParticipation
from models.geographic.precinct import Precinct
from models.precincts import snapshot_started

ABSTAIN = "abstain"
RACE_PREFIX = "race_"
ALREADY_VOTED = "You have already voted in this election."
UNAVAILABLE = "This ballot is not open for voting right now."


class VotingError(Exception):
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
    content: dict[str, Any]
    ballot_id: int


def _eligibility(user_id: int, election_id: int, *, lock: bool = False) -> int:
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


def _is_open(ballot: Ballot, election: Election, now: datetime) -> bool:
    """UC12/UC13: voting only while the manager-activated window is open."""
    if ballot.activation_start is None or ballot.activation_end is None:
        return False
    if now < election.start_date or now >= election.end_date:
        return False
    return ballot.activation_start <= now < ballot.activation_end


def _ui_content(
    election: Election, precinct: Precinct, ballot: Ballot
) -> dict[str, Any]:
    races = getRaces(ballot)
    if not races:
        raise VotingError(UNAVAILABLE, HTTPStatus.CONFLICT)
    return {
        "election_name": election.name,
        "precinct_name": precinct.precinct_name,
        "races": [
            {
                "race_id": race.race_id,
                "name": race.name,
                "candidates": [
                    {
                        "candidate_id": candidate.candidate_id,
                        "name": candidate.name,
                        "party_affiliation": candidate.party_affiliation,
                        "biography": candidate.biography,
                        "platform_summary": candidate.platform_summary,
                    }
                    for candidate in race.candidates
                ],
            }
            for race in races
        ],
    }


def voter_election_schedule() -> dict[str, list[Election]]:
    now = guards.database_utc_now()
    elections = DBService.execute(
        select(Election)
        .where(col(Election.end_date) > now)
        .order_by(col(Election.start_date), col(Election.election_id))
    ).all()
    return {
        "in_progress": [
            election for election in elections if election.start_date <= now
        ],
        "upcoming": [election for election in elections if election.start_date > now],
    }


def voter_elections(user_id: int) -> list[VoterElection]:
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
    now = guards.database_utc_now()
    result = []
    for election, precinct in rows:
        if election.election_id in voted:
            state = VoterBallotState.VOTED
        else:
            try:
                ballot = getBallot(election.election_id, precinct.precinct_id)
            except ValueError:
                ballot = None
            if ballot is not None and _is_open(ballot, election, now):
                state = VoterBallotState.OPEN
            elif now >= election.end_date:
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
    """UC13.1: voter opens precinct ballot races (vote or abstain per race)."""
    snapshot_started()
    precinct_id = _eligibility(user_id, election_id)
    if ElectionParticipation.has_voted(election_id, user_id):
        raise VotingError(ALREADY_VOTED, HTTPStatus.CONFLICT)
    try:
        election, precinct = guards.read_pair(election_id, precinct_id)
        ballot = getBallot(election_id, precinct_id)
    except ValueError:
        raise VotingError(UNAVAILABLE, HTTPStatus.CONFLICT) from None
    if not _is_open(ballot, election, guards.database_utc_now()):
        raise VotingError(UNAVAILABLE, HTTPStatus.CONFLICT)
    return OpenBallot(_ui_content(election, precinct, ballot), ballot.ballot_id)


def read_selections(
    content: dict[str, Any], form: Mapping[str, object]
) -> dict[int, int | None]:
    """UC13.3: map form choices to a per-race summary (candidate or abstain)."""
    races = {race["race_id"]: race for race in content["races"]}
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
        allowed = {candidate["candidate_id"] for candidate in race["candidates"]}
        if not (value.isascii() and value.isdecimal()) or int(value) not in allowed:
            raise VotingError(
                "Your ballot contained an invalid selection. Reload and try again.",
                HTTPStatus.BAD_REQUEST,
            )
        selections[race_id] = int(value)
    return selections


def cast_vote(user_id: int, election_id: int, form: Mapping[str, object]) -> None:
    """UC13 / UC13.5 / UC13.6: cast once; audit that voter voted; never store choices."""
    snapshot_started()
    with DBService.transaction():
        precinct_id = _eligibility(user_id, election_id)
        try:
            election, precinct = guards.lock_pair(election_id, precinct_id)
            ballot = getBallot(election_id, precinct_id, lock=True)
        except ValueError:
            raise VotingError(UNAVAILABLE, HTTPStatus.CONFLICT) from None
        if not _is_open(ballot, election, guards.database_utc_now()):
            raise VotingError(UNAVAILABLE, HTTPStatus.CONFLICT)
        _eligibility(user_id, election_id, lock=True)
        if ElectionParticipation.has_voted(election_id, user_id, lock=True):
            raise VotingError(ALREADY_VOTED, HTTPStatus.CONFLICT)
        selections = read_selections(_ui_content(election, precinct, ballot), form)
        for candidate_id in sorted(c for c in selections.values() if c is not None):
            Candidate.increment_vote_count(candidate_id)
            # UC14: the same count at the voter's precinct, never tied to them.
            PrecinctTally.increment(election_id, precinct_id, candidate_id)
        DBService.execute(
            ElectionParticipation(election_id=election_id, user_id=user_id)
        )
        record_precinct_event(
            AuditAction.VOTE_CAST,
            actor_user_id=user_id,
            affected_user_id=user_id,
            row_id=election_id,
            summary="ballot cast",
        )
