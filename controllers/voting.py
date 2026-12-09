"""UC05 controllers: a Voter opens, reviews, and casts their precinct ballot.

Selections appear only on the voter's ballot editor and review page before
casting. The cast response redirects to a generic receipt (UC05-FR02).
Every page is sent with Cache-Control: no-store.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Any
from urllib.parse import urlencode

from controllers.base.presentation import public_data
from controllers.base.rendering import page_response
from controllers.base.response import Response
from services.internal import votingService
from services.internal.votingService import ABSTAIN, RACE_PREFIX, VotingError
from services.security import session as session_service
from services.security.hashing import generate_csrf_token, validate_csrf_token

CSRF_SCOPE = "/vote"


def _page(
    screen: str, title: str, status: HTTPStatus = HTTPStatus.OK, **values: Any
) -> Response:
    return page_response(
        screen, {"role": "Voter", "title": title, **values}, status=status
    )


def _problem(error: VotingError) -> Response:
    heading = {
        HTTPStatus.UNAUTHORIZED: "Sign in to vote",
        HTTPStatus.FORBIDDEN: "Voting unavailable",
        HTTPStatus.NOT_FOUND: "Election not found",
        HTTPStatus.CONFLICT: "Ballot unavailable",
    }.get(error.status, "Ballot not accepted")
    return _page(
        "vote-problem",
        heading,
        error.status,
        heading=heading,
        message=error.message,
    )


def _voter(session_token: str | None) -> int:
    account = session_service.get_session(session_token)
    if account is None:
        raise VotingError("Sign in to continue.", HTTPStatus.UNAUTHORIZED)
    if account["role_name"] != "Voter":
        raise VotingError("Only Voter accounts can cast ballots.", HTTPStatus.FORBIDDEN)
    return int(account["user_id"])


def _positive(value: object) -> int:
    text = str(value or "").strip()
    if not (text.isascii() and text.isdecimal()) or not 0 < int(text) <= 2_147_483_647:
        raise VotingError("Election not found.", HTTPStatus.NOT_FOUND)
    return int(text)


def _hidden(session_token: str | None, election_id: int) -> dict[str, str | int]:
    return {
        "csrf_token": generate_csrf_token(session_token, CSRF_SCOPE),
        "election_id": election_id,
    }


def _ballot_page(
    content: dict[str, Any],
    session_token: str | None,
    election_id: int,
    selections: dict[str, int | str] | None = None,
) -> Response:
    return _page(
        "vote-ballot",
        "My ballot",
        snapshot=public_data(content),
        hidden=_hidden(session_token, election_id),
        race_prefix=RACE_PREFIX,
        abstain=ABSTAIN,
        selections=selections or {},
    )


def vote_home(session_token: str | None = None, overview: str = "") -> Response:
    try:
        user_id = _voter(session_token)
    except VotingError as error:
        return _problem(error)
    overview_data = (
        {"schedule": public_data(votingService.voter_election_schedule())}
        if overview == "1"
        else {}
    )
    return _page(
        "vote-list",
        "My ballot",
        elections=public_data(votingService.voter_elections(user_id)),
        **overview_data,
    )


def vote_ballot(election_id: str = "", session_token: str | None = None) -> Response:
    try:
        user_id = _voter(session_token)
        identifier = _positive(election_id)
        ballot = votingService.open_ballot(user_id, identifier)
    except VotingError as error:
        return _problem(error)
    return _ballot_page(ballot.content, session_token, identifier)


def vote_review(
    session_token: str | None = None,
    csrf_token: str = "",
    election_id: str = "",
    change_choices: str = "",
    **form: object,
) -> Response:
    if not validate_csrf_token(session_token, CSRF_SCOPE, csrf_token):
        return _problem(
            VotingError(
                "Your session form expired. Reload and try again.", HTTPStatus.FORBIDDEN
            )
        )
    try:
        user_id = _voter(session_token)
        identifier = _positive(election_id)
        ballot = votingService.open_ballot(user_id, identifier)
        selections = votingService.read_selections(ballot.content, form)
    except VotingError as error:
        return _problem(error)
    content = ballot.content
    fields = {
        f"{RACE_PREFIX}{race_id}": ABSTAIN if candidate_id is None else candidate_id
        for race_id, candidate_id in selections.items()
    }
    if change_choices == "1":
        return _ballot_page(content, session_token, identifier, fields)

    candidates = {
        candidate["candidate_id"]: candidate
        for race in content["races"]
        for candidate in race["candidates"]
    }
    choices = []
    for race in content["races"]:
        candidate = candidates.get(selections[race["race_id"]])
        choices.append(
            {
                "race": race["name"],
                "choice": candidate["name"] if candidate else "Left blank",
                "party_affiliation": (
                    candidate["party_affiliation"] if candidate else None
                ),
            }
        )
    return _page(
        "vote-review",
        "Review your ballot",
        election=content["election_name"],
        precinct=content["precinct_name"],
        choices=choices,
        hidden=_hidden(session_token, identifier),
        selections=fields,
    )


def vote_cast(
    session_token: str | None = None,
    csrf_token: str = "",
    election_id: str = "",
    **form: object,
) -> Response:
    if not validate_csrf_token(session_token, CSRF_SCOPE, csrf_token):
        return _problem(
            VotingError(
                "Your session form expired. Reload and try again.", HTTPStatus.FORBIDDEN
            )
        )
    try:
        user_id = _voter(session_token)
        identifier = _positive(election_id)
        votingService.cast_vote(user_id, identifier, form)
    except VotingError as error:
        return _problem(error)
    return Response(
        status=HTTPStatus.SEE_OTHER,
        location="/vote/done",
        headers={"Cache-Control": "no-store"},
    )


def vote_done(session_token: str | None = None) -> Response:
    try:
        _voter(session_token)
    except VotingError as error:
        return _problem(error)
    return _page("vote-done", "Vote recorded")
