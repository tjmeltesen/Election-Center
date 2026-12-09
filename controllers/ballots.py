"""Ballot UI: status list, create details, review races, confirm create."""

from http import HTTPStatus
import json
from urllib.parse import urlencode

from sqlalchemy.exc import SQLAlchemyError

from controllers.base.rendering import page_response
from controllers.base.response import Response
from models.dbservice import DBService
from models.auditing.audit_action import AuditAction
from models.auditing.precinct_audit import record_precinct_event
from models.elections import guards
from models.elections.ballot import Ballot, getBallot, getRaces
from models.elections.election import Election
from models.elections.guards import BallotAccessError, BallotConflictError
from models.geographic.precinct import Precinct
from services.security import session
from services.security.hashing import generate_csrf_token, validate_csrf_token
from services.timezones import CENTRAL_TIME_ZONE, central_to_utc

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
    return Response(
        status=status,
        body=json.dumps(data).encode(),
        headers={"Content-Type": "application/json", "Cache-Control": "no-store"},
    )


def _message(text: str, status: HTTPStatus, as_json: bool = True) -> Response:
    if as_json:
        return ballot_json({"error": text}, status)
    return page_response(
        "message", {"title": "Precinct ballots", "message": text}, status=status
    )


def _failure(error: Exception, as_json: bool = True) -> Response:
    if isinstance(error, BallotAccessError):
        return _message("Access denied.", HTTPStatus.FORBIDDEN, as_json)
    if isinstance(error, SQLAlchemyError):
        return _message(
            "Ballot temporarily unavailable. Please try again.",
            HTTPStatus.SERVICE_UNAVAILABLE,
            as_json,
        )
    status = (
        HTTPStatus.CONFLICT
        if isinstance(error, BallotConflictError)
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
    try:
        account = _account(session_token, as_json=False)
        if isinstance(account, Response):
            return account
        if election_id or precinct_id:
            _ballot_id(election_id)
            _ballot_id(precinct_id)
        else:
            _filters(election_name, precinct_search)
        return page_response("ballots", {"role": account[1]})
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


def _optional_ballot(election_id: int, precinct_id: int) -> Ballot | None:
    try:
        return getBallot(election_id, precinct_id)
    except ValueError:
        return None


def _races_payload(ballot: Ballot) -> list[dict]:
    return [
        {
            "name": race.name,
            "candidates": [{"name": c.name} for c in race.candidates],
        }
        for race in getRaces(ballot)
    ]


def _activation_fields(ballot: Ballot | None) -> dict[str, object]:
    return {
        "activation_start": (
            ballot.activation_start.isoformat(sep=" ")
            if ballot and ballot.activation_start
            else None
        ),
        "activation_end": (
            ballot.activation_end.isoformat(sep=" ")
            if ballot and ballot.activation_end
            else None
        ),
        "activated": bool(ballot and ballot.activation_start and ballot.activation_end),
    }


def ballot_list_data(
    *,
    session_token: str | None,
    election_name: str = "",
    precinct_search: str = "",
    election_id: str = "",
    precinct_id: str = "",
) -> Response:
    """Status list: created (UC9) and activated (UC12) per pair."""
    try:
        account = _account(session_token)
        if isinstance(account, Response):
            return account
        actor, role = account
        if election_id or precinct_id:
            eid, pid = _ballot_id(election_id), _ballot_id(precinct_id)
            with DBService.transaction():
                election, precinct = guards.require_authorized_pair(
                    actor, eid, pid, lock=False
                )
                ballot = _optional_ballot(eid, pid)
            payload: dict[str, object] = {
                **_pair(election, precinct),
                **_election_window(election),
                "created": ballot is not None,
                **_activation_fields(ballot),
            }
            if ballot is not None:
                payload["csrf"] = generate_csrf_token(
                    session_token, "/ballots/activate"
                )
            return ballot_json(payload)
        election_name, precinct_search = _filters(election_name, precinct_search)
        with DBService.transaction():
            manager_id = None if role == "Administrator" else actor
            pairs = guards.participating_pairs(
                manager_id=manager_id,
                election_name=election_name,
                precinct_search=precinct_search,
            )
            rows = []
            for election, precinct in pairs:
                ballot = _optional_ballot(election.election_id, precinct.precinct_id)
                rows.append(
                    {
                        **_pair(election, precinct, location=True),
                        "election_date": election.start_date.date().isoformat(),
                        "start": election.start_date.isoformat(sep=" "),
                        "created": ballot is not None,
                        **_activation_fields(ballot),
                    }
                )
        return ballot_json(
            {
                "pairs": rows,
                "election_name": election_name,
                "precinct_search": precinct_search,
            }
        )
    except (ValueError, SQLAlchemyError) as error:
        return _failure(error)


def ballot_creation_data(*, session_token: str | None) -> Response:
    try:
        account = _account(session_token, role="Administrator")
        if isinstance(account, Response):
            return account
        with DBService.transaction():
            guards.role_for(account[0], lock=False)
            pairs = guards.participating_pairs(manager_id=None, ungenerated_only=True)
        return ballot_json(
            {
                "pairs": [
                    {
                        **_pair(election, precinct, location=True),
                        **_election_window(election),
                    }
                    for election, precinct in pairs
                ]
            }
        )
    except (ValueError, SQLAlchemyError) as error:
        return _failure(error)


def ballot_preview_data(
    *, session_token: str | None, election_id: str = "", precinct_id: str = ""
) -> Response:
    """Review step: races on this ballot; CSRF when ready to confirm create."""
    try:
        account = _account(session_token)
        if isinstance(account, Response):
            return account
        actor, role = account
        eid, pid = _ballot_id(election_id), _ballot_id(precinct_id)
        with DBService.transaction():
            election, precinct = guards.require_authorized_pair(
                actor, eid, pid, lock=False
            )
            ballot = _optional_ballot(eid, pid)
            races = _races_payload(
                ballot
                if ballot is not None
                else Ballot(election_id=eid, precinct_id=pid)
            )
        created = ballot is not None
        payload: dict[str, object] = {
            **_pair(election, precinct),
            **_election_window(election),
            "created": created,
            "races": races,
        }
        if not created and role == "Administrator":
            payload["csrf"] = generate_csrf_token(session_token, "/ballots/generate")
        return ballot_json(payload)
    except (ValueError, SQLAlchemyError) as error:
        return _failure(error)


def ballot_generate(*, session_token: str | None = None, **fields: object) -> Response:
    """UC9 confirm create after review: election_id + precinct_id only."""
    try:
        account = _account(session_token, role="Administrator")
        if isinstance(account, Response):
            return account
        token = fields.pop("csrf_token", None)
        if not isinstance(token, str) or not validate_csrf_token(
            session_token, "/ballots/generate", token
        ):
            return _message("Open the ballot again and retry.", HTTPStatus.FORBIDDEN)
        confirmed = fields.pop("confirmed", None)
        if confirmed not in (True, "true", "yes", "on", "1"):
            raise ValueError("Confirm ballot creation after review")
        election_id = _ballot_id(fields.pop("election_id", None))
        precinct_id = _ballot_id(fields.pop("precinct_id", None))
        if fields:
            raise ValueError("Unexpected ballot fields.")
        with DBService.transaction():
            election, _p = guards.require_authorized_pair(
                account[0], election_id, precinct_id, required_role="Administrator"
            )
            if guards.database_utc_now() >= election.start_date:
                raise BallotConflictError(
                    "Create the ballot before the election starts"
                )
            Ballot.create(election_id=election_id, precinct_id=precinct_id)
        return ballot_json(
            {"location": _pair_url("/ballots", election_id, precinct_id)}
        )
    except (ValueError, SQLAlchemyError) as error:
        return _failure(error)


def ballot_activate(*, session_token: str | None = None, **fields: object) -> Response:
    """UC12: manager/admin set or clear the activation window for a precinct ballot."""
    try:
        account = _account(session_token)
        if isinstance(account, Response):
            return account
        token = fields.pop("csrf_token", None)
        if not isinstance(token, str) or not validate_csrf_token(
            session_token, "/ballots/activate", token
        ):
            return _message("Open the ballot again and retry.", HTTPStatus.FORBIDDEN)
        election_id = _ballot_id(fields.pop("election_id", None))
        precinct_id = _ballot_id(fields.pop("precinct_id", None))
        action = str(fields.pop("action", "activate")).strip().lower()
        start = fields.pop("local_start", None) or fields.pop("activation_start", None)
        end = fields.pop("local_end", None) or fields.pop("activation_end", None)
        time_zone = fields.pop("time_zone", "UTC")
        if time_zone not in ("UTC", CENTRAL_TIME_ZONE):
            raise ValueError("Select a supported time zone")
        if fields:
            raise ValueError("Unexpected ballot fields.")
        with DBService.transaction():
            election, _p = guards.require_authorized_pair(
                account[0], election_id, precinct_id
            )
            ballot = getBallot(election_id, precinct_id, lock=True)
            if action in {"deactivate", "clear"}:
                ballot.deactivate()
                record_precinct_event(
                    AuditAction.BALLOT_DEACTIVATED,
                    actor_user_id=account[0],
                    row_id=ballot.ballot_id,
                    summary=f"election_id: {election_id}, precinct_id: {precinct_id}",
                )
                location = "/ballots?notice=deactivated"
            elif action in {"activate", "set", ""}:
                if start in (None, "") or end in (None, ""):
                    raise ValueError("Enter an activation start and end time")
                from models.elections.ballot import BallotBase

                window = BallotBase.model_validate(
                    {
                        "election_id": election_id,
                        "precinct_id": precinct_id,
                        "activation_start": start,
                        "activation_end": end,
                    }
                )
                if (
                    window.activation_start is None
                    or window.activation_end is None
                    or window.activation_start >= window.activation_end
                ):
                    raise ValueError("Enter a valid activation start and end time")
                starts, ends = window.activation_start, window.activation_end
                if time_zone == CENTRAL_TIME_ZONE:
                    starts, ends = central_to_utc(starts), central_to_utc(ends)
                if starts < election.start_date or ends > election.end_date:
                    raise ValueError("Activation must stay inside the election window")
                ballot.activate(starts, ends)
                record_precinct_event(
                    AuditAction.BALLOT_ACTIVATED,
                    actor_user_id=account[0],
                    row_id=ballot.ballot_id,
                    summary=(
                        f"election_id: {election_id}, precinct_id: {precinct_id}, "
                        f"window: {starts.isoformat()} -> {ends.isoformat()} UTC"
                    ),
                )
                location = "/ballots?notice=activated"
            else:
                raise ValueError("Choose activate or deactivate")
        return ballot_json({"location": location})
    except (ValueError, SQLAlchemyError) as error:
        return _failure(error)
