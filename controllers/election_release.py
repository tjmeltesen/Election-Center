from http import HTTPStatus

from controllers.base.response import Response
from controllers.base.view_helpers import message_response
from controllers.election_release_views import ElectionReleaseView
from controllers.election_views import ElectionResultView
from models.elections.election import ELECTION_MANAGE_ROLES
from models.elections.election_eligibility import ElectionEligibility
from models.users.user import User
from services import get_logger
from services.external.gmail import GmailService
from services.external.messaging.components.base import Email
from services.internal import electionService
from services.security import session
from services.security.electionValidation import valid_record_id
from services.security.hashing import generate_csrf_token, validate_csrf_token
from services.security.rbac import check_permission

logger = get_logger(__name__)

RELEASE_PATH = "/elections/races/release"


def race_release_form(race_id: str = "", session_token: str | None = None) -> Response:
    # admins only
    role = _current_role(session_token)
    denial = check_permission(role, ELECTION_MANAGE_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    try:
        number = _record_id(race_id, "race_id")
    except ValueError:
        return _bad_record_id()
    noun = "race"
    # load the record and anything blocking the delete, failure is a 503
    try:
        name = electionService.record_name("races", number)
        blocked = electionService.release_blocker(number) if name else None
    except Exception:
        logger.exception("Election release page lookup failed.")
        return message_response(
            f"Unable to load this {noun}. Please try again.",
            HTTPStatus.SERVICE_UNAVAILABLE,
        )
    if name is None:
        logger.warning("Election delete rejected: status=404 reason=record_not_found")
        return message_response(f"This {noun} no longer exists.", HTTPStatus.NOT_FOUND)
    return ElectionReleaseView(
        role,
        number,
        name,
        generate_csrf_token(session_token, RELEASE_PATH),
        blocked or "",
    ).render()


def release_race(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    role = _current_role(session_token)
    denial = check_permission(role, ELECTION_MANAGE_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    if not validate_csrf_token(session_token, RELEASE_PATH, csrf_token):
        return _csrf_failed()

    try:
        race_id = _record_id(_text(submission, "race_id"), "race_id")
    except ValueError:
        return _bad_record_id()
    race = electionService.get_race(race_id)
    if race is None:
        return message_response("This race no longer exists.", HTTPStatus.NOT_FOUND)
    blocked = electionService.claim_race_release(race_id, session_token)
    if blocked:
        return message_response(blocked, HTTPStatus.CONFLICT)
    candidates = electionService.list_candidates(race_id)

    eligibility_models = ElectionEligibility.get_eligible_voters(race.election_id)

    parts = []
    for can in candidates:
        parts.append(f"{can.name}: {can.vote_count} votes")
    result = "\n".join(parts)

    for el in eligibility_models:
        user = User.get_by_id(el.user_id)
        if user is None:
            logger.warning("Election results email skipped: voter record missing")
            continue
        email = Email.build_email(
            to=user.email,
            subject="Election Results",
            body=f"Results for the {race.name} race:\n\n{result}",
        )
        try:
            GmailService().send_email(email)
        except Exception:
            logger.exception("Election results email failed: race_id=%s", race_id)

    return ElectionResultView(role, "races", race.name, "released").render()


def _record_id(value: str, field: str) -> int:
    if valid_record_id(value):
        return int(value)
    logger.warning(
        "Election form rejected: status=400 field=%s reason=expected_positive_integer",
        field,
    )
    raise ValueError("Invalid record id")


def _current_role(session_token: str | None) -> str | None:
    try:
        account = session.get_session(session_token)
    except Exception:
        logger.exception("Election session lookup failed")
        return None
    return str(account["role_name"]) if account else None


def _unsupported_kind() -> Response:
    logger.warning("Election delete rejected: status=400 reason=unsupported_kind")
    return message_response(
        "Select a supported election section.", HTTPStatus.BAD_REQUEST
    )


# 400 for a bad record id
def _bad_record_id() -> Response:
    return message_response(
        f"Select an existing race to release.", HTTPStatus.BAD_REQUEST
    )


# name for a page shown again after an error, a failed lookup just gives blank
def _name_or_blank(kind: str, record_id: int) -> str:
    try:
        return electionService.record_name(kind, record_id) or ""
    except Exception:
        logger.exception("Election name lookup failed: kind=%s", kind)
        return ""


def _csrf_failed() -> Response:
    return message_response(
        "Invalid or expired form. Reload and try again.", HTTPStatus.FORBIDDEN
    )


def _text(submission: dict[str, object], name: str) -> str:
    value = submission.get(name, "")
    return value if isinstance(value, str) else ""
