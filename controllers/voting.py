"""UC05 controllers: a Voter opens, reviews, and casts their precinct ballot.

Selections appear only on the voter's own review page before casting. The
cast response is a redirect to a page that says only that the vote was
recorded (UC05-FR02). Every page is sent with Cache-Control: no-store.
"""

from __future__ import annotations

from html import escape
from http import HTTPStatus
from urllib.parse import urlencode

from controllers.base.navigation import account_navigation
from controllers.base.rendering import render_page, template, utc_time
from controllers.base.response import Response
from models.elections.ballot import BallotSnapshot
from services.internal import votingService
from services.internal.votingService import (
    ABSTAIN,
    RACE_PREFIX,
    VoterBallotState,
    VotingError,
)
from services.security import session as session_service
from services.security.hashing import generate_csrf_token, validate_csrf_token

CSRF_SCOPE = "/vote"


def _head(title: str) -> str:
    return template("voting/head.html").substitute(title=escape(title))


def _page(
    filename: str, title: str, status: HTTPStatus = HTTPStatus.OK, **values: str | int
) -> Response:
    return render_page(
        filename,
        status=status,
        head=_head(title),
        navigation=account_navigation("vote", "Voter"),
        **values,
    )


def _problem(error: VotingError) -> Response:
    heading = {
        HTTPStatus.UNAUTHORIZED: "Sign in to vote",
        HTTPStatus.FORBIDDEN: "Voting unavailable",
        HTTPStatus.NOT_FOUND: "Election not found",
        HTTPStatus.CONFLICT: "Ballot unavailable",
    }.get(error.status, "Ballot not accepted")
    return _page(
        "voting/problem.html",
        heading,
        error.status,
        heading=escape(heading),
        message=escape(error.message),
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


def _ballot_url(election_id: int) -> str:
    return "/vote/ballot?" + urlencode({"election_id": election_id})


def _hidden(session_token: str | None, election_id: int, revision: int) -> str:
    return template("voting/hidden.html").substitute(
        csrf_token=escape(generate_csrf_token(session_token, CSRF_SCOPE)),
        election_id=election_id,
        revision=revision,
    )


def vote_home(session_token: str | None = None) -> Response:
    try:
        user_id = _voter(session_token)
    except VotingError as error:
        return _problem(error)
    row = template("voting/list_row.html")
    link = template("voting/open_link.html")
    rows = "".join(
        row.substitute(
            name=escape(item.name),
            precinct=escape(item.precinct_name),
            opens=utc_time(item.start_date),
            closes=utc_time(item.end_date),
            action=(
                link.substitute(url=escape(_ballot_url(item.election_id)))
                if item.state == VoterBallotState.OPEN
                else escape(item.state.value)
            ),
        )
        for item in votingService.voter_elections(user_id)
    ) or template("precincts/empty_row.html").substitute(
        columns=4,
        message="You are not eligible for any election yet. Eligibility is set "
        "when an election starts, from the precinct covering your ZIP+4.",
    )
    return _page("voting/list.html", "Vote", rows=rows)


def _races(
    snapshot: BallotSnapshot, chosen: dict[int, int | None] | None = None
) -> str:
    race = template("voting/race.html")
    choice = template("voting/choice.html")
    chosen = chosen or {}
    return "".join(
        race.substitute(
            race_id=item.race_id,
            name=escape(item.name),
            abstain_checked=(
                " checked"
                if item.race_id in chosen and chosen[item.race_id] is None
                else ""
            ),
            choices="".join(
                choice.substitute(
                    race_id=item.race_id,
                    candidate_id=candidate.candidate_id,
                    name=escape(candidate.name),
                    checked=(
                        " checked"
                        if chosen.get(item.race_id) == candidate.candidate_id
                        else ""
                    ),
                )
                for candidate in item.candidates
            ),
        )
        for item in snapshot.races
    )


def vote_ballot(election_id: str = "", session_token: str | None = None) -> Response:
    try:
        user_id = _voter(session_token)
        identifier = _positive(election_id)
        ballot = votingService.open_ballot(user_id, identifier)
    except VotingError as error:
        return _problem(error)
    snapshot = ballot.snapshot
    return _page(
        "voting/ballot.html",
        snapshot.election_name,
        election=escape(snapshot.election_name),
        precinct=escape(snapshot.precinct_name),
        hidden=_hidden(session_token, identifier, ballot.revision),
        races=_races(snapshot),
    )


def vote_review(
    session_token: str | None = None,
    csrf_token: str = "",
    election_id: str = "",
    revision: str = "",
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
        if str(ballot.revision) != revision:
            raise VotingError(
                "This ballot changed while you were voting. Review it again.",
                HTTPStatus.CONFLICT,
            )
        selections = votingService.read_selections(ballot.snapshot, form)
    except VotingError as error:
        return _problem(error)
    snapshot = ballot.snapshot
    item = template("voting/review_item.html")
    field = template("voting/hidden_field.html")
    names = {
        candidate.candidate_id: candidate.name
        for race in snapshot.races
        for candidate in race.candidates
    }
    return _page(
        "voting/review.html",
        "Review your ballot",
        election=escape(snapshot.election_name),
        precinct=escape(snapshot.precinct_name),
        choices="".join(
            item.substitute(
                race=escape(race.name),
                choice=escape(
                    "Left blank"
                    if selections[race.race_id] is None
                    else names[selections[race.race_id]]  # type: ignore[index]
                ),
            )
            for race in snapshot.races
        ),
        hidden=_hidden(session_token, identifier, ballot.revision),
        fields="".join(
            field.substitute(
                name=f"{RACE_PREFIX}{race_id}",
                value=ABSTAIN if candidate_id is None else candidate_id,
            )
            for race_id, candidate_id in selections.items()
        ),
        back_url=escape(_ballot_url(identifier)),
    )


def vote_cast(
    session_token: str | None = None,
    csrf_token: str = "",
    election_id: str = "",
    revision: str = "",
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
        if not (revision.isascii() and revision.isdecimal()):
            raise VotingError(
                "Reload the ballot and try again.", HTTPStatus.BAD_REQUEST
            )
        votingService.cast_vote(user_id, identifier, int(revision), form)
    except VotingError as error:
        return _problem(error)
    # UC05-FR02: the success response carries nothing about the vote.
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
    return _page("voting/done.html", "Vote recorded")
