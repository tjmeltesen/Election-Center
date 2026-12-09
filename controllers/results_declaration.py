"""UC14: Poll Managers review and declare their precinct's results."""

from http import HTTPStatus
from urllib.parse import urlencode

from sqlalchemy.exc import SQLAlchemyError

from controllers.base.presentation import public_data
from controllers.base.rendering import page_response
from controllers.base.response import Response
from models.elections import guards
from services.internal import resultsService as results
from services.logger import get_logger
from services.security import session
from services.security.electionValidation import valid_record_id
from services.security.hashing import generate_csrf_token, validate_csrf_token

logger = get_logger(__name__)

DECLARE_PATH = "/results/declare"
DECLARATION_ROLES = {"Administrator", "Poll Manager"}
NOTICES = {
    "declared": "Precinct results declared.",
    "published": "Precinct results declared. Every precinct has now declared, "
    "so the election results are published.",
}


def _account(session_token: str | None) -> tuple[int, str] | Response:
    account = session.get_session(session_token)
    if account is None:
        return _message("Authentication required.", HTTPStatus.UNAUTHORIZED)
    role = str(account["role_name"])
    if role not in DECLARATION_ROLES:
        return _message("Access denied.", HTTPStatus.FORBIDDEN, role)
    return int(account["user_id"]), role


def _message(text: str, status: HTTPStatus, role: str = "") -> Response:
    return page_response(
        "precinct-declaration",
        {"role": role, "errors": {"declaration": text}},
        status=status,
    )


def _failure(error: Exception, role: str) -> Response:
    if isinstance(error, guards.BallotAccessError):
        return _message("Access denied for this precinct.", HTTPStatus.FORBIDDEN, role)
    if isinstance(error, guards.BallotConflictError):
        return _message(str(error), HTTPStatus.CONFLICT, role)
    if isinstance(error, SQLAlchemyError):
        logger.exception("Precinct declaration failed")
        return _message(
            "Declarations are temporarily unavailable. Please try again.",
            HTTPStatus.SERVICE_UNAVAILABLE,
            role,
        )
    return _message(str(error), HTTPStatus.BAD_REQUEST, role)


def _pair(election_id: str, precinct_id: str) -> tuple[int, int]:
    if not (valid_record_id(election_id) and valid_record_id(precinct_id)):
        raise ValueError("Select an election and precinct from the list.")
    return int(election_id), int(precinct_id)


def declaration_page(
    *,
    session_token: str | None,
    election_id: str = "",
    precinct_id: str = "",
    notice: str = "",
) -> Response:
    """List the actor's precincts, or one precinct's counts and declare form."""
    account = _account(session_token)
    if isinstance(account, Response):
        return account
    actor, role = account
    try:
        if not election_id and not precinct_id:
            rows = results.list_declarations(actor)
            return page_response(
                "precinct-declaration",
                {
                    "role": role,
                    "message": NOTICES.get(notice, ""),
                    "precincts": public_data(
                        [
                            {
                                "election_id": row.election.election_id,
                                "election": row.election.name,
                                "end_date": row.election.end_date,
                                "precinct_id": row.precinct.precinct_id,
                                "precinct": row.precinct.precinct_name,
                                "status": row.status,
                            }
                            for row in rows
                        ]
                    ),
                },
            )
        pair = _pair(election_id, precinct_id)
        view = results.precinct_results(actor, *pair)
        message = NOTICES.get(notice, "")
        remaining = view.remaining_precincts
        if notice == "declared" and remaining:
            pending = (
                "1 precinct still needs"
                if remaining == 1
                else f"{remaining} precincts still need"
            )
            message += f" {pending} to declare before election results are published."
            if role == "Poll Manager":
                message += " An administrator can declare outstanding precincts."
        form = None
        if view.status == results.AWAITING:
            form = {
                "election_id": pair[0],
                "precinct_id": pair[1],
                "csrf_token": generate_csrf_token(session_token, DECLARE_PATH),
            }
        return page_response(
            "precinct-declaration",
            {
                "role": role,
                "message": message,
                "detail": public_data(
                    {
                        "election": view.election.name,
                        "end_date": view.election.end_date,
                        "precinct": view.precinct.precinct_name,
                        "status": view.status,
                        "declared_at": view.declared_at,
                        "races": [
                            {
                                "name": name,
                                "candidates": [
                                    {"name": candidate, "votes": votes}
                                    for candidate, votes in candidates
                                ],
                            }
                            for name, candidates in view.races
                        ],
                    }
                ),
                "form": form,
            },
        )
    except (ValueError, SQLAlchemyError) as error:
        return _failure(error, role)


def declare_submission(
    *,
    session_token: str | None = None,
    csrf_token: str = "",
    election_id: str = "",
    precinct_id: str = "",
    confirmed: str = "",
    **unexpected: object,
) -> Response:
    """Record the precinct declaration after an explicit confirmation."""
    account = _account(session_token)
    if isinstance(account, Response):
        return account
    actor, role = account
    if not validate_csrf_token(session_token, DECLARE_PATH, csrf_token):
        return _message(
            "Invalid or expired form. Reload and try again.", HTTPStatus.FORBIDDEN, role
        )
    try:
        if unexpected:
            raise ValueError("Unexpected declaration fields.")
        if confirmed != "yes":
            raise ValueError("Confirm the counts before declaring this precinct.")
        pair = _pair(election_id, precinct_id)
        published = results.declare_precinct(actor, *pair)
    except (ValueError, SQLAlchemyError) as error:
        return _failure(error, role)
    query = urlencode(
        {
            "election_id": pair[0],
            "precinct_id": pair[1],
            "notice": "published" if published else "declared",
        }
    )
    return Response(
        status=HTTPStatus.SEE_OTHER,
        location=f"{DECLARE_PATH}?{query}",
        headers={"Cache-Control": "no-store"},
    )
