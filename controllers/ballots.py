"""Ballot page shell, authenticated data, and form submissions."""

from html import escape
from http import HTTPStatus
import json
from urllib.parse import urlencode

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from controllers.base.navigation import account_navigation
from controllers.base.rendering import render_page
from controllers.base.response import Response
from models.elections.ballot import BallotApproval, BallotStatus
from models.elections.election import Election
from models.geographic.precinct import Precinct
from services.internal import ballotService as ballots
from services.security import session
from services.security.ballot_tokens import preview_proof, verify_preview_proof
from services.security.hashing import generate_csrf_token, validate_csrf_token

BALLOT_ROLES = {"Administrator", "Poll Manager"}


def _ballot_id(value: object) -> int:
    if isinstance(value, str) and len(value) <= 10 and value.isascii():
        if value.isdecimal() and 0 < int(value) <= 2147483647:
            return int(value)
    raise ValueError("Enter a valid election or precinct ID.")


def _pair_url(path: str, election_id: int, precinct_id: int) -> str:
    query = urlencode({"election_id": election_id, "precinct_id": precinct_id})
    return f"{path}?{query}"


def ballot_json(
    data: dict[str, object], status: HTTPStatus = HTTPStatus.OK
) -> Response:
    """Return ballot JSON with caching disabled."""
    return Response(
        status=status,
        body=json.dumps(data).encode(),
        headers={"Content-Type": "application/json", "Cache-Control": "no-store"},
    )


def _message(text: str, status: HTTPStatus, as_json: bool = True) -> Response:
    if as_json:
        return ballot_json({"error": text}, status)
    return render_page(
        "common/message.html",
        status=status,
        title="Precinct ballots",
        heading="Precinct ballots",
        message=escape(text),
    )


def _failure(error: Exception, as_json: bool = True) -> Response:
    if isinstance(error, ballots.BallotAccessError):
        return _message("Access denied.", HTTPStatus.FORBIDDEN, as_json)
    if isinstance(error, SQLAlchemyError):
        return _message(
            "Ballot temporarily unavailable. Please try again.",
            HTTPStatus.SERVICE_UNAVAILABLE,
            as_json,
        )
    status = (
        HTTPStatus.CONFLICT
        if isinstance(error, ballots.BallotConflictError)
        else HTTPStatus.BAD_REQUEST
    )
    return _message(str(error), status, as_json)


def _account(
    token: str | None, *, role: str = "", as_json: bool = True
) -> tuple[int, str] | Response:
    account = session.get_session(token)
    if account is None:
        return _message("Authentication required.", HTTPStatus.UNAUTHORIZED, as_json)
    actual_role = str(account["role_name"])
    if actual_role not in BALLOT_ROLES or (role and role != actual_role):
        return _message("Access denied.", HTTPStatus.FORBIDDEN, as_json)
    return int(account["user_id"]), actual_role


def _filters(election_name: str, precinct_search: str) -> tuple[str, str]:
    election_name, precinct_search = election_name.strip(), precinct_search.strip()
    if max(len(election_name), len(precinct_search)) > 255:
        raise ValueError("Enter at most 255 characters per filter.")
    return election_name, precinct_search


def ballot_page(
    *,
    session_token: str | None,
    election_id: str = "",
    precinct_id: str = "",
    election_name: str = "",
    precinct_search: str = "",
) -> Response:
    """Serve the application shell at any authorized ballot screen URL."""
    try:
        account = _account(session_token, as_json=False)
        if isinstance(account, Response):
            return account
        if election_id or precinct_id:
            _ballot_id(election_id)
            _ballot_id(precinct_id)
        else:
            _filters(election_name, precinct_search)
        _, role = account
        return render_page(
            "ballots/page.html",
            navigation=account_navigation("ballots", role),
            role=role,
        )
    except (ValueError, SQLAlchemyError) as error:
        return _failure(error, as_json=False)


def _pair(
    election: Election, precinct: Precinct, *, location: bool = False
) -> dict[str, object]:
    label = precinct.precinct_name
    if location:
        city = precinct.city
        county = city.county
        label = f"{label}, {city.city_name}, {county.county_name}, {county.state.state_name}"
    return {
        "election_id": election.election_id,
        "precinct_id": precinct.precinct_id,
        "election": election.name,
        "precinct": label,
    }


def _election_window(election: Election) -> dict[str, str]:
    return {
        "start": election.start_date.isoformat(sep=" "),
        "end": election.end_date.isoformat(sep=" "),
    }


def ballot_list_data(
    *,
    session_token: str | None,
    election_name: str = "",
    precinct_search: str = "",
    election_id: str = "",
    precinct_id: str = "",
) -> Response:
    """Return a status list or the status and schedule of a selected ballot."""
    try:
        account = _account(session_token)
        if isinstance(account, Response):
            return account
        if election_id or precinct_id:
            view = ballots.preview_ballot(
                account[0], _ballot_id(election_id), _ballot_id(precinct_id)
            )
            ballot = view.ballot
            return ballot_json(
                {
                    **_pair(view.election, view.precinct),
                    "status": view.status,
                    "outdated": view.outdated,
                    "can_edit": account[1] == "Administrator" and view.can_regenerate,
                    "activation_start": (
                        ballot.activation_start.isoformat(sep=" ")
                        if ballot and ballot.activation_start is not None
                        else None
                    ),
                    "activation_end": (
                        ballot.activation_end.isoformat(sep=" ")
                        if ballot and ballot.activation_end is not None
                        else None
                    ),
                }
            )
        election_name, precinct_search = _filters(election_name, precinct_search)
        rows = ballots.list_ballots(
            account[0], election_name=election_name, precinct_search=precinct_search
        )
        return ballot_json(
            {
                "pairs": [
                    {
                        **_pair(row.election, row.precinct, location=True),
                        "election_date": row.election.start_date.date().isoformat(),
                        "status": row.status,
                        "outdated": row.outdated,
                        "can_edit": (
                            account[1] == "Administrator" and row.can_regenerate
                        ),
                        "ready_for_approval": (
                            row.status == BallotStatus.DRAFT and not row.outdated
                        ),
                    }
                    for row in rows
                ],
                "election_name": election_name,
                "precinct_search": precinct_search,
            }
        )
    except (ValueError, SQLAlchemyError) as error:
        return _failure(error)


def ballot_creation_data(*, session_token: str | None) -> Response:
    """Return the upcoming pairs that can receive a ballot."""
    try:
        account = _account(session_token, role="Administrator")
        if isinstance(account, Response):
            return account
        return ballot_json(
            {
                "pairs": [
                    {
                        **_pair(election, precinct, location=True),
                        **_election_window(election),
                    }
                    for election, precinct in ballots.list_creation_pairs(account[0])
                ]
            }
        )
    except (ValueError, SQLAlchemyError) as error:
        return _failure(error)


def ballot_setup_data(
    *, session_token: str | None, election_id: str = "", precinct_id: str = ""
) -> Response:
    """Return the election window and current ballot revision for setup."""
    try:
        account = _account(session_token, role="Administrator")
        if isinstance(account, Response):
            return account
        view = ballots.ballot_setup(
            account[0], _ballot_id(election_id), _ballot_id(precinct_id)
        )
        return ballot_json(
            {
                **_pair(view.election, view.precinct),
                **_election_window(view.election),
                "revision": view.ballot.revision if view.ballot else None,
                "csrf": generate_csrf_token(
                    session_token,
                    "/ballots/setup" if view.ballot else "/ballots/generate",
                ),
            }
        )
    except (ValueError, SQLAlchemyError) as error:
        return _failure(error)


def ballot_preview_data(
    *, session_token: str | None, election_id: str = "", precinct_id: str = ""
) -> Response:
    """Return a stored preview and issue the manager review proof when eligible."""
    try:
        account = _account(session_token)
        if isinstance(account, Response):
            return account
        pair = _ballot_id(election_id), _ballot_id(precinct_id)
        view = ballots.preview_ballot(account[0], *pair)
        ballot, snapshot = view.ballot, view.snapshot
        content = None
        if ballot and snapshot:
            content = {
                "election_name": snapshot.election_name,
                "precinct_name": snapshot.precinct_name,
                "revision": ballot.revision,
                "races": [
                    {
                        "name": race.name,
                        "candidates": [
                            {"name": candidate.name} for candidate in race.candidates
                        ],
                    }
                    for race in snapshot.races
                ],
            }
        response = ballot_json(
            {
                "status": view.status,
                "outdated": view.outdated,
                "snapshot": content,
            }
        )
        if (
            ballot
            and snapshot
            and view.status == BallotStatus.DRAFT
            and not view.outdated
        ):
            proof = preview_proof(
                session_token,
                ballot_id=ballot.ballot_id,
                revision=ballot.revision,
                digest=ballots.snapshot_digest(snapshot),
            )
            response.cookies.append(
                session.cookie_header(
                    "ballot_review_proof", proof, path="/ballots/approve"
                )
            )
        return response
    except (ValueError, SQLAlchemyError) as error:
        return _failure(error)


def ballot_approval_data(
    *,
    session_token: str | None,
    ballot_review_proof: str | None = None,
    election_id: str = "",
    precinct_id: str = "",
) -> Response:
    """Return approval form data after the account reviews the current Draft."""
    try:
        account = _account(session_token)
        if isinstance(account, Response):
            return account
        pair = _ballot_id(election_id), _ballot_id(precinct_id)
        view = ballots.preview_ballot(account[0], *pair)
        ballot, snapshot = view.ballot, view.snapshot
        form = None
        message = ""
        if view.outdated:
            message = "The administrator must update this ballot before approval."
        elif not ballot or not snapshot or view.status != BallotStatus.DRAFT:
            message = "This ballot is unavailable for approval."
        elif not verify_preview_proof(
            session_token,
            ballot_review_proof,
            ballot_id=ballot.ballot_id,
            revision=ballot.revision,
            digest=ballots.snapshot_digest(snapshot),
        ):
            message = "Open the Preview tab and review this ballot before approving it."
        else:
            form = {
                "revision": ballot.revision,
                "proof": ballot_review_proof,
                "csrf": generate_csrf_token(session_token, "/ballots/activate"),
            }
        return ballot_json(
            {
                **_pair(view.election, view.precinct),
                **_election_window(view.election),
                "message": message,
                "form": form,
            }
        )
    except (ValueError, SQLAlchemyError) as error:
        return _failure(error)


def _ballot_submit(
    action: str, /, *, session_token: str | None, **fields: object
) -> Response:
    try:
        role = "" if action == "activate" else "Administrator"
        account = _account(session_token, role=role)
        if isinstance(account, Response):
            return account
        token = fields.pop("csrf_token", None)
        if not isinstance(token, str) or not validate_csrf_token(
            session_token, f"/ballots/{action}", token
        ):
            return _message("Open the ballot again and retry.", HTTPStatus.FORBIDDEN)
        election_id = _ballot_id(fields.pop("election_id", None))
        precinct_id = _ballot_id(fields.pop("precinct_id", None))
        actor = account[0]
        if action == "activate":
            ballots.approve_ballot(
                actor,
                election_id,
                precinct_id,
                BallotApproval.model_validate(fields),
                session_token=session_token or "",
            )
        elif action == "setup":
            revision = _ballot_id(fields.pop("expected_revision", None))
            confirmed = fields.pop("confirmed", None) == "yes"
            if fields:
                raise ValueError("Unexpected ballot fields.")
            ballots.regenerate_ballot(
                actor,
                election_id,
                precinct_id,
                expected_revision=revision,
                confirmed=confirmed,
            )
        else:
            if fields:
                raise ValueError("Unexpected ballot fields.")
            ballots.generate_ballot(actor, election_id, precinct_id)
        path = "/ballots" if action == "activate" else "/ballots/preview"
        return ballot_json({"location": _pair_url(path, election_id, precinct_id)})
    except ValidationError:
        return _message(
            "Enter both dates and times and confirm approval.",
            HTTPStatus.BAD_REQUEST,
        )
    except (ValueError, SQLAlchemyError) as error:
        return _failure(error)


def ballot_setup_submit(
    *, session_token: str | None = None, **fields: object
) -> Response:
    """Regenerate a saved ballot from the current election configuration."""
    return _ballot_submit("setup", session_token=session_token, **fields)


def ballot_generate(*, session_token: str | None = None, **fields: object) -> Response:
    """Generate a ballot for the selected election and precinct."""
    return _ballot_submit("generate", session_token=session_token, **fields)


def ballot_activate(*, session_token: str | None = None, **fields: object) -> Response:
    """Approve the reviewed ballot and its voting schedule."""
    return _ballot_submit("activate", session_token=session_token, **fields)
