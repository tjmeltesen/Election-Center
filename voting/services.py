"""Voting workflows, tallying, precinct declarations, and declared election results."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from http import HTTPStatus
from typing import Any

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models import F, Prefetch
from django.utils import timezone

from accounts.models import Account
from auditing.models import AuditAction, AuditEvent
from common.messaging import send_email_safe
from common.validators import parse_positive_int
from elections.models import (
    Ballot,
    Candidate,
    Election,
    ElectionEligibility,
    ElectionPrecinct,
    ElectionStatus,
    ManagerAssignment,
    Race,
    RaceApplicability,
)
from elections.services import refresh_election_statuses, snapshot_started_elections
from geography.models import Precinct
from voting.models import ElectionParticipation, PrecinctDeclaration, PrecinctTally

logger = logging.getLogger(__name__)

ABSTAIN = "abstain"
RACE_PREFIX = "race_"
ALREADY_VOTED = "You have already voted in this election."
UNAVAILABLE = "This ballot is not open for voting right now."
NOT_CLOSED = "Results can be declared once polling closes."
ALREADY_DECLARED = "This precinct has already been declared."

STATUS_AWAITING = "Awaiting declaration"
STATUS_DECLARED = "Declared"
STATUS_POLLING = "Polling not closed"

_IGNORED_FORM_KEYS = frozenset(
    {"csrfmiddlewaretoken", "csrf_token", "election_id", "change_choices"}
)


class VotingError(Exception):
    """Domain error raised during voter ballot access, review, or casting."""

    def __init__(self, message: str, status_code: int = HTTPStatus.BAD_REQUEST) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = int(status_code)


class ResultsError(Exception):
    """Domain error raised during results viewing or precinct declaration."""

    def __init__(self, message: str, status_code: int = HTTPStatus.BAD_REQUEST) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = int(status_code)


def _require_voter(voter: Any) -> Account:
    if voter is None or not getattr(voter, "is_authenticated", False):
        raise VotingError("Sign in to continue.", HTTPStatus.UNAUTHORIZED)
    if (
        voter.role != "Voter"
        or voter.account_status != "Approved"
        or voter.must_change_password
    ):
        raise VotingError(
            "Only Voter accounts can cast ballots.", HTTPStatus.FORBIDDEN
        )
    return voter


def _require_declaration_actor(actor: Any) -> Account:
    if actor is None or not getattr(actor, "is_authenticated", False):
        raise ResultsError("Authentication required.", HTTPStatus.UNAUTHORIZED)
    if (
        actor.account_status != "Approved"
        or actor.must_change_password
        or actor.role not in {"Administrator", "Poll Manager"}
    ):
        raise ResultsError("Access denied.", HTTPStatus.FORBIDDEN)
    return actor


def _require_positive_id(
    value: object,
    exc_cls: type[VotingError] | type[ResultsError],
    message: str,
    status_code: int,
) -> int:
    if isinstance(value, bool):
        raise exc_cls(message, status_code)
    parsed = parse_positive_int(value if isinstance(value, (int, str)) else None)
    if parsed is None:
        raise exc_cls(message, status_code)
    return parsed


def _is_ballot_open(ballot: Ballot | None, election: Election, now: datetime) -> bool:
    if ballot is None:
        return False
    if ballot.activation_start is None or ballot.activation_end is None:
        return False
    if now < election.start_date or now >= election.end_date:
        return False
    return ballot.activation_start <= now < ballot.activation_end


def _profile_info(precinct: Precinct) -> dict[str, str | None]:
    try:
        profile = precinct.profile
    except ObjectDoesNotExist:
        return {
            "polling_location": None,
            "office_name": None,
            "office_phone": None,
            "office_email": None,
            "office_mailing_address": None,
        }
    return {
        "polling_location": profile.polling_location,
        "office_name": profile.office_name,
        "office_phone": profile.office_phone,
        "office_email": profile.office_email,
        "office_mailing_address": profile.office_mailing_address,
    }


def _load_precinct_races(
    election_id: int, precinct_id: int, *, by_votes: bool = False
) -> list[Race]:
    race_ids = RaceApplicability.objects.filter(
        election_id=election_id,
        precinct_id=precinct_id,
    ).values_list("race_id", flat=True)
    candidate_order = (
        ("-vote_count", "display_order", "candidate_id")
        if by_votes
        else ("display_order", "candidate_id")
    )
    return list(
        Race.objects.filter(election_id=election_id, race_id__in=race_ids)
        .order_by("display_order", "race_id")
        .prefetch_related(
            Prefetch(
                "candidates",
                queryset=Candidate.objects.order_by(*candidate_order),
            )
        )
    )


def _serialize_races(races: list[Race]) -> list[dict[str, Any]]:
    return [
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
                for candidate in race.candidates.all()
            ],
        }
        for race in races
    ]


def _extract_submitted_races(raw_selections: Mapping[object, object]) -> dict[int, Any]:
    submitted: dict[int, Any] = {}
    has_getlist = hasattr(raw_selections, "getlist")
    for key, value in raw_selections.items():
        if isinstance(key, int) and not isinstance(key, bool):
            race_id = key
        elif isinstance(key, str):
            if key in _IGNORED_FORM_KEYS:
                continue
            if key.startswith(RACE_PREFIX):
                suffix = key[len(RACE_PREFIX) :]
                race_id = parse_positive_int(suffix) if suffix.isascii() and suffix.isdecimal() else None
            elif key.isascii() and key.isdecimal():
                race_id = parse_positive_int(key)
            else:
                raise VotingError(
                    "Your ballot did not match the races on it. Reload and try again.",
                    HTTPStatus.BAD_REQUEST,
                )
            if race_id is None:
                raise VotingError(
                    "Your ballot did not match the races on it. Reload and try again.",
                    HTTPStatus.BAD_REQUEST,
                )
        else:
            raise VotingError(
                "Your ballot did not match the races on it. Reload and try again.",
                HTTPStatus.BAD_REQUEST,
            )

        if has_getlist:
            values = raw_selections.getlist(key)  # type: ignore[attr-defined]
            if len(values) != 1:
                raise VotingError(
                    "Select at most one candidate in each race.",
                    HTTPStatus.BAD_REQUEST,
                )
            value = values[0]

        if race_id in submitted:
            raise VotingError(
                "Select at most one candidate in each race.",
                HTTPStatus.BAD_REQUEST,
            )
        submitted[race_id] = value
    return submitted


def _parse_selections(
    races: list[dict[str, Any]], raw_selections: Mapping[object, object]
) -> dict[int, int | None]:
    race_map = {race["race_id"]: race for race in races}
    submitted = _extract_submitted_races(raw_selections)
    if set(submitted) - set(race_map):
        raise VotingError(
            "Your ballot did not match the races on it. Reload and try again.",
            HTTPStatus.BAD_REQUEST,
        )
    if set(race_map) - set(submitted):
        raise VotingError(
            "Choose a candidate or leave the race blank in every race.",
            HTTPStatus.BAD_REQUEST,
        )
    selections: dict[int, int | None] = {}
    for race_id, race in race_map.items():
        value = submitted[race_id]
        if isinstance(value, bool):
            raise VotingError(
                "Your ballot contained an invalid selection. Reload and try again.",
                HTTPStatus.BAD_REQUEST,
            )
        if value == ABSTAIN:
            selections[race_id] = None
            continue
        allowed = {candidate["candidate_id"] for candidate in race["candidates"]}
        if isinstance(value, int):
            candidate_id = value
        elif isinstance(value, str) and value.isascii() and value.isdecimal():
            candidate_id = int(value)
        else:
            raise VotingError(
                "Select at most one candidate in each race."
                if isinstance(value, (list, tuple, set))
                else "Your ballot contained an invalid selection. Reload and try again.",
                HTTPStatus.BAD_REQUEST,
            )
        if candidate_id not in allowed:
            raise VotingError(
                "Your ballot contained an invalid selection. Reload and try again.",
                HTTPStatus.BAD_REQUEST,
            )
        selections[race_id] = candidate_id
    return selections


def list_voter_elections(voter: Account) -> list[dict[str, Any]]:
    """List elections where the voter is eligible, with ballot window and location info."""
    voter = _require_voter(voter)
    refresh_election_statuses()
    snapshot_started_elections()
    now = timezone.now()

    eligible_pairs: dict[int, tuple[Election, Precinct]] = {}
    eligibilities = (
        ElectionEligibility.objects.filter(user=voter)
        .select_related("election", "precinct", "precinct__profile")
    )
    for elig in eligibilities:
        if elig.precinct is not None:
            eligible_pairs[elig.election_id] = (elig.election, elig.precinct)

    if voter.precinct_id is not None:
        upcoming_links = (
            ElectionPrecinct.objects.filter(
                precinct_id=voter.precinct_id,
                election__start_date__gt=now,
            )
            .select_related("election", "precinct", "precinct__profile")
        )
        for link in upcoming_links:
            eligible_pairs.setdefault(link.election_id, (link.election, link.precinct))

    if not eligible_pairs:
        return []

    voted_ids = set(
        ElectionParticipation.objects.filter(
            user=voter,
            election_id__in=eligible_pairs.keys(),
        ).values_list("election_id", flat=True)
    )
    ballots_by_pair = {
        (ballot.election_id, ballot.precinct_id): ballot
        for ballot in Ballot.objects.filter(election_id__in=eligible_pairs.keys())
    }

    rows: list[dict[str, Any]] = []
    for election_id, (election, precinct) in eligible_pairs.items():
        has_voted = election_id in voted_ids
        ballot = ballots_by_pair.get((election_id, precinct.precinct_id))
        if has_voted:
            state = "Voted"
        elif _is_ballot_open(ballot, election, now):
            state = "Open"
        elif now >= election.end_date:
            state = "Closed"
        else:
            state = "Not open"

        rows.append(
            {
                "election_id": election.election_id,
                "name": election.name,
                "start_date": election.start_date,
                "end_date": election.end_date,
                "election_status": election.election_status,
                "precinct_id": precinct.precinct_id,
                "precinct_name": precinct.precinct_name,
                "state": state,
                "has_voted": has_voted,
                "activation_start": ballot.activation_start if ballot else None,
                "activation_end": ballot.activation_end if ballot else None,
                **_profile_info(precinct),
            }
        )

    rows.sort(key=lambda item: (-item["end_date"].timestamp(), item["election_id"]))
    return rows


def open_ballot(voter: Account, election_id: int | str) -> dict[str, Any]:
    """Verify voter eligibility and active ballot window, then return ballot races."""
    voter = _require_voter(voter)
    eid = _require_positive_id(
        election_id, VotingError, "Election not found.", HTTPStatus.NOT_FOUND
    )
    refresh_election_statuses()
    snapshot_started_elections()

    eligibility = (
        ElectionEligibility.objects.select_related("election", "precinct")
        .filter(election_id=eid, user=voter)
        .first()
    )
    if eligibility is None:
        raise VotingError(
            "You are not eligible to vote in this election.", HTTPStatus.NOT_FOUND
        )
    if ElectionParticipation.objects.filter(election_id=eid, user=voter).exists():
        raise VotingError(ALREADY_VOTED, HTTPStatus.CONFLICT)

    election = eligibility.election
    precinct = eligibility.precinct
    if precinct is None:
        raise VotingError(UNAVAILABLE, HTTPStatus.CONFLICT)

    ballot = Ballot.objects.filter(election_id=eid, precinct=precinct).first()
    if not _is_ballot_open(ballot, election, timezone.now()):
        raise VotingError(UNAVAILABLE, HTTPStatus.CONFLICT)

    races = _load_precinct_races(eid, precinct.precinct_id)
    if not races:
        raise VotingError(UNAVAILABLE, HTTPStatus.CONFLICT)

    assert ballot is not None
    return {
        "ballot_id": ballot.ballot_id,
        "election_id": election.election_id,
        "election_name": election.name,
        "precinct_id": precinct.precinct_id,
        "precinct_name": precinct.precinct_name,
        "races": _serialize_races(races),
    }


def review_ballot(
    voter: Account,
    election_id: int | str,
    raw_selections: Mapping[object, object],
) -> dict[str, Any]:
    """Validate voter selections for every ballot race without recording a vote."""
    ballot_data = open_ballot(voter, election_id)
    selections = _parse_selections(ballot_data["races"], raw_selections)
    candidates_by_id = {
        candidate["candidate_id"]: candidate
        for race in ballot_data["races"]
        for candidate in race["candidates"]
    }
    choices = []
    for race in ballot_data["races"]:
        selected_id = selections[race["race_id"]]
        candidate = candidates_by_id.get(selected_id) if selected_id is not None else None
        choices.append(
            {
                "race_id": race["race_id"],
                "race": race["name"],
                "candidate_id": selected_id,
                "choice": candidate["name"] if candidate else "Left blank",
                "party_affiliation": (
                    candidate["party_affiliation"] if candidate else None
                ),
            }
        )
    return {
        "ballot_id": ballot_data["ballot_id"],
        "election_id": ballot_data["election_id"],
        "election_name": ballot_data["election_name"],
        "precinct_id": ballot_data["precinct_id"],
        "precinct_name": ballot_data["precinct_name"],
        "selections": selections,
        "fields": {
            f"{RACE_PREFIX}{race_id}": ABSTAIN if cand_id is None else cand_id
            for race_id, cand_id in selections.items()
        },
        "choices": choices,
    }


def cast_vote(
    voter: Account,
    election_id: int | str,
    raw_selections: Mapping[object, object],
) -> None:
    """Atomically record participation and increment tallies without linking voter to choices."""
    voter = _require_voter(voter)
    eid = _require_positive_id(
        election_id, VotingError, "Election not found.", HTTPStatus.NOT_FOUND
    )
    refresh_election_statuses()
    snapshot_started_elections()

    with transaction.atomic():
        election = Election.objects.select_for_update().filter(election_id=eid).first()
        eligibility = (
            ElectionEligibility.objects.select_for_update()
            .filter(election_id=eid, user=voter)
            .first()
        )
        if election is None or eligibility is None:
            raise VotingError(
                "You are not eligible to vote in this election.", HTTPStatus.NOT_FOUND
            )
        if eligibility.precinct_id is None:
            raise VotingError(UNAVAILABLE, HTTPStatus.CONFLICT)

        ballot = (
            Ballot.objects.select_for_update()
            .filter(election_id=eid, precinct_id=eligibility.precinct_id)
            .first()
        )
        if not _is_ballot_open(ballot, election, timezone.now()):
            raise VotingError(UNAVAILABLE, HTTPStatus.CONFLICT)

        if (
            ElectionParticipation.objects.select_for_update()
            .filter(election_id=eid, user=voter)
            .exists()
        ):
            raise VotingError(ALREADY_VOTED, HTTPStatus.CONFLICT)

        races = _load_precinct_races(eid, eligibility.precinct_id)
        if not races:
            raise VotingError(UNAVAILABLE, HTTPStatus.CONFLICT)

        selections = _parse_selections(_serialize_races(races), raw_selections)

        ElectionParticipation.objects.create(election=election, user=voter)

        for candidate_id in sorted(c for c in selections.values() if c is not None):
            Candidate.objects.select_for_update().get(candidate_id=candidate_id)
            Candidate.objects.filter(candidate_id=candidate_id).update(
                vote_count=F("vote_count") + 1
            )
            tally, created = PrecinctTally.objects.select_for_update().get_or_create(
                election_id=eid,
                precinct_id=eligibility.precinct_id,
                candidate_id=candidate_id,
                defaults={"vote_count": 1},
            )
            if not created:
                PrecinctTally.objects.filter(pk=tally.pk).update(
                    vote_count=F("vote_count") + 1
                )

        AuditEvent.log(
            action=AuditAction.VOTE_CAST,
            actor_user_id=voter.user_id,
            affected_user_id=voter.user_id,
            table_name="election",
            row_id=eid,
            summary="ballot cast",
        )


def list_declared_elections() -> list[dict[str, Any]]:
    """Return ended elections whose aggregate results have been declared."""
    now = timezone.now()
    elections = Election.objects.filter(
        election_status=ElectionStatus.DECLARED,
        end_date__lte=now,
    ).order_by("-end_date", "election_id")
    return [
        {
            "election_id": election.election_id,
            "name": election.name,
            "end_date": election.end_date,
            "election_status": election.election_status,
        }
        for election in elections
    ]


def get_declared_election_results(election_id: int | str) -> dict[str, Any]:
    """Return aggregate race and candidate totals for a declared ended election."""
    eid = _require_positive_id(
        election_id,
        ResultsError,
        "Select an election from the results list.",
        HTTPStatus.BAD_REQUEST,
    )
    now = timezone.now()
    election = Election.objects.filter(
        election_id=eid,
        election_status=ElectionStatus.DECLARED,
        end_date__lte=now,
    ).first()
    if election is None:
        raise ResultsError(
            "Results are unavailable for this election.", HTTPStatus.NOT_FOUND
        )

    races = (
        Race.objects.filter(election=election)
        .order_by("display_order", "race_id")
        .prefetch_related(
            Prefetch(
                "candidates",
                queryset=Candidate.objects.order_by(
                    "-vote_count", "display_order", "candidate_id"
                ),
            )
        )
    )
    return {
        "election_id": election.election_id,
        "name": election.name,
        "end_date": election.end_date,
        "election_status": election.election_status,
        "races": [
            {
                "race_id": race.race_id,
                "name": race.name,
                "candidates": [
                    {
                        "candidate_id": candidate.candidate_id,
                        "name": candidate.name,
                        "vote_count": candidate.vote_count,
                        "party_affiliation": candidate.party_affiliation,
                    }
                    for candidate in race.candidates.all()
                ],
            }
            for race in races
        ],
    }


def _manager_precinct_for_election(actor: Account, election_id: int) -> int | None:
    override = (
        ManagerAssignment.objects.filter(election_id=election_id, manager=actor)
        .values_list("precinct_id", flat=True)
        .first()
    )
    return override if override is not None else actor.precinct_id


def _undeclared_precinct_count(election_id: int) -> int:
    declared_ids = PrecinctDeclaration.objects.filter(
        election_id=election_id
    ).values("precinct_id")
    return (
        ElectionPrecinct.objects.filter(election_id=election_id)
        .exclude(precinct_id__in=declared_ids)
        .count()
    )


def list_declarable_precincts(actor: Account) -> list[dict[str, Any]]:
    """List participating election/precinct pairs visible to an admin or poll manager."""
    actor = _require_declaration_actor(actor)
    links = ElectionPrecinct.objects.select_related("election", "precinct").all()
    if actor.role == "Poll Manager":
        overrides = dict(
            ManagerAssignment.objects.filter(manager=actor).values_list(
                "election_id", "precinct_id"
            )
        )
        filtered_links = [
            link
            for link in links
            if overrides.get(link.election_id, actor.precinct_id) == link.precinct_id
        ]
    else:
        filtered_links = list(links)

    declared_pairs = set(
        PrecinctDeclaration.objects.values_list("election_id", "precinct_id")
    )
    now = timezone.now()
    rows: list[dict[str, Any]] = []
    for link in filtered_links:
        election = link.election
        precinct = link.precinct
        if (election.election_id, precinct.precinct_id) in declared_pairs:
            status = STATUS_DECLARED
        elif now >= election.end_date:
            status = STATUS_AWAITING
        else:
            status = STATUS_POLLING
        rows.append(
            {
                "election_id": election.election_id,
                "election_name": election.name,
                "end_date": election.end_date,
                "precinct_id": precinct.precinct_id,
                "precinct_name": precinct.precinct_name,
                "status": status,
            }
        )

    rows.sort(
        key=lambda row: (
            row["status"] != STATUS_AWAITING,
            -row["end_date"].timestamp(),
            row["precinct_name"],
        )
    )
    return rows


def get_declaration_detail(
    actor: Account, election_id: int | str, precinct_id: int | str
) -> dict[str, Any]:
    """Return a precinct's per-race tally and declaration status after polling closes."""
    actor = _require_declaration_actor(actor)
    eid = _require_positive_id(
        election_id,
        ResultsError,
        "Select an election and precinct from the list.",
        HTTPStatus.BAD_REQUEST,
    )
    pid = _require_positive_id(
        precinct_id,
        ResultsError,
        "Select an election and precinct from the list.",
        HTTPStatus.BAD_REQUEST,
    )
    link = (
        ElectionPrecinct.objects.select_related("election", "precinct")
        .filter(election_id=eid, precinct_id=pid)
        .first()
    )
    if link is None:
        raise ResultsError(
            "Precinct does not participate in this election.", HTTPStatus.NOT_FOUND
        )
    if actor.role == "Poll Manager" and _manager_precinct_for_election(actor, eid) != pid:
        raise ResultsError("Access denied for this precinct.", HTTPStatus.FORBIDDEN)

    election = link.election
    precinct = link.precinct
    if timezone.now() < election.end_date:
        raise ResultsError(NOT_CLOSED, HTTPStatus.CONFLICT)

    declaration = PrecinctDeclaration.objects.filter(
        election_id=eid, precinct_id=pid
    ).first()
    counts = dict(
        PrecinctTally.objects.filter(election_id=eid, precinct_id=pid).values_list(
            "candidate_id", "vote_count"
        )
    )
    races = _load_precinct_races(eid, pid)
    return {
        "election_id": election.election_id,
        "election_name": election.name,
        "end_date": election.end_date,
        "precinct_id": precinct.precinct_id,
        "precinct_name": precinct.precinct_name,
        "status": STATUS_DECLARED if declaration else STATUS_AWAITING,
        "declared_at": declaration.declared_at if declaration else None,
        "remaining_precincts": (
            _undeclared_precinct_count(eid) if declaration else None
        ),
        "races": [
            {
                "race_id": race.race_id,
                "name": race.name,
                "candidates": [
                    {
                        "candidate_id": candidate.candidate_id,
                        "name": candidate.name,
                        "vote_count": counts.get(candidate.candidate_id, 0),
                    }
                    for candidate in race.candidates.all()
                ],
            }
            for race in races
        ],
    }


def _notify_results_safely(election_id: int) -> None:
    try:
        results = get_declared_election_results(election_id)
    except Exception:
        logger.exception("Results notification failed: election_id=%s", election_id)
        return
    body = "\n\n".join(
        f"{race['name']}:\n"
        + "\n".join(
            f"  {cand['name']}: {cand['vote_count']} votes"
            for cand in race["candidates"]
        )
        for race in results["races"]
    )
    subject = f"Results declared: {results['name']}"
    message = f"Results for {results['name']} are now available.\n\n{body}"
    for eligibility in ElectionEligibility.objects.filter(
        election_id=election_id
    ).select_related("user"):
        if eligibility.user.email:
            send_email_safe(eligibility.user.email, subject, message)


def declare_precinct_results(
    actor: Account, election_id: int | str, precinct_id: int | str
) -> dict[str, Any]:
    """Record a precinct declaration and publish the election once all precincts declare."""
    actor = _require_declaration_actor(actor)
    eid = _require_positive_id(
        election_id,
        ResultsError,
        "Select an election and precinct from the list.",
        HTTPStatus.BAD_REQUEST,
    )
    pid = _require_positive_id(
        precinct_id,
        ResultsError,
        "Select an election and precinct from the list.",
        HTTPStatus.BAD_REQUEST,
    )

    with transaction.atomic():
        locked_actor = (
            Account.objects.select_for_update()
            .filter(
                user_id=actor.user_id,
                account_status="Approved",
                must_change_password=False,
            )
            .first()
        )
        if locked_actor is None or locked_actor.role not in {
            "Administrator",
            "Poll Manager",
        }:
            raise ResultsError("Access denied.", HTTPStatus.FORBIDDEN)

        election = Election.objects.select_for_update().filter(election_id=eid).first()
        link = (
            ElectionPrecinct.objects.select_for_update()
            .filter(election_id=eid, precinct_id=pid)
            .first()
        )
        if election is None or link is None:
            raise ResultsError(
                "Precinct does not participate in this election.", HTTPStatus.NOT_FOUND
            )
        if (
            locked_actor.role == "Poll Manager"
            and _manager_precinct_for_election(locked_actor, eid) != pid
        ):
            raise ResultsError("Access denied for this precinct.", HTTPStatus.FORBIDDEN)

        now = timezone.now()
        if now < election.end_date:
            raise ResultsError(NOT_CLOSED, HTTPStatus.CONFLICT)

        if (
            PrecinctDeclaration.objects.select_for_update()
            .filter(election_id=eid, precinct_id=pid)
            .exists()
        ):
            raise ResultsError(ALREADY_DECLARED, HTTPStatus.CONFLICT)

        PrecinctDeclaration.objects.create(
            election=election,
            precinct_id=pid,
            declared_by=locked_actor,
            declared_at=now,
        )
        AuditEvent.log(
            action=AuditAction.PRECINCT_RESULTS_DECLARED,
            actor_user_id=locked_actor.user_id,
            table_name="precinct",
            row_id=pid,
            summary=f"election_id: {eid}",
        )

        remaining = _undeclared_precinct_count(eid)
        published = False
        if remaining == 0:
            updated = (
                Election.objects.filter(election_id=eid, end_date__lte=now)
                .exclude(election_status=ElectionStatus.DECLARED)
                .update(election_status=ElectionStatus.DECLARED)
            )
            if updated:
                published = True
                AuditEvent.log(
                    action=AuditAction.ELECTION_RESULTS_DECLARED,
                    actor_user_id=locked_actor.user_id,
                    table_name="election",
                    row_id=eid,
                    summary=f"status: {ElectionStatus.DECLARED}",
                )
                transaction.on_commit(lambda: _notify_results_safely(eid))

    return {
        "election_id": eid,
        "precinct_id": pid,
        "declared_at": now,
        "published": published,
        "remaining_precincts": remaining,
    }
