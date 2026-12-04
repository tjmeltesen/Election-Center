from http import HTTPStatus

from controllers.base.response import Response
from controllers.base.view_helpers import message_response
from controllers.election_delete_views import ElectionDeleteView
from controllers.election_edit import (
    _csrf_failed,
    _current_role,
    _not_permitted,
    _record_id,
    _text,
)
from controllers.election_views import TAB_NOUNS, ElectionResultView
from models.elections import ELECTION_MANAGE_ROLES, ElectionValidationError
from services.internal import electionService
from services.logger import get_logger
from services.security.hashing import generate_csrf_token, validate_csrf_token
from services.security.rbac import check_permission

# logger for this file
logger = get_logger(__name__)

# where the delete form posts, csrf token is tied to it
DELETE_PATH = "/elections/delete"


# 400 for a kind that isn't elections/races/candidates
def _unsupported_kind() -> Response:
    logger.warning("Election delete rejected: status=400 reason=unsupported_kind")
    return message_response(
        "Select a supported election section.", HTTPStatus.BAD_REQUEST
    )


# 400 for a bad record id
def _bad_record_id(kind: str) -> Response:
    noun, _ = TAB_NOUNS[kind]
    return message_response(
        f"Select an existing {noun} to delete.", HTTPStatus.BAD_REQUEST
    )


# name for a page shown again after an error, a failed lookup just gives blank
def _name_or_blank(kind: str, record_id: int) -> str:
    try:
        return electionService.record_name(kind, record_id) or ""
    except Exception:
        logger.exception("Election name lookup failed: kind=%s", kind)
        return ""


# delete page, GET /elections/delete
# blocked records get a warning and no delete button
def election_delete_form(
    kind: str = "", record_id: str = "", session_token: str | None = None
) -> Response:
    # admins only
    role = _current_role(session_token)
    denial = check_permission(role, ELECTION_MANAGE_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    if kind not in electionService.DELETE_KINDS:
        return _unsupported_kind()
    try:
        number = _record_id(record_id, "record_id")
    except ValueError:
        return _bad_record_id(kind)
    noun, _ = TAB_NOUNS[kind]
    # load the record and anything blocking the delete, failure is a 503
    try:
        name = electionService.record_name(kind, number)
        blocked = electionService.delete_blocker(kind, number) if name else None
    except Exception:
        logger.exception("Election delete page lookup failed: kind=%s", kind)
        return message_response(
            f"Unable to load this {noun}. Please try again.",
            HTTPStatus.SERVICE_UNAVAILABLE,
        )
    if name is None:
        logger.warning("Election delete rejected: status=404 reason=record_not_found")
        return message_response(f"This {noun} no longer exists.", HTTPStatus.NOT_FOUND)
    return ElectionDeleteView(
        role,
        kind,
        number,
        name,
        generate_csrf_token(session_token, DELETE_PATH),
        blocked or "",
    ).render()


# deletes what the page asked for, POST /elections/delete
def election_delete_submission(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    # same role check as the page
    role = _current_role(session_token)
    denial = check_permission(role, ELECTION_MANAGE_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    # csrf token has to match this login and url
    if not validate_csrf_token(session_token, DELETE_PATH, csrf_token):
        return _csrf_failed()
    kind = _text(submission, "kind")
    if kind not in electionService.DELETE_KINDS:
        return _unsupported_kind()
    try:
        number = _record_id(_text(submission, "record_id"), "record_id")
    except ValueError:
        return _bad_record_id(kind)
    noun, _ = TAB_NOUNS[kind]
    page_token = generate_csrf_token(session_token, DELETE_PATH)
    try:
        name = electionService.delete_record(kind, number, session_token)
    # gone is a plain 404, blocked shows the page again as a 409
    # the log only has field names and status, never what they typed
    except ElectionValidationError as error:
        logger.warning(
            "Election delete rejected: kind=%s status=%s field_errors=%s",
            kind,
            error.status,
            error.errors,
        )
        message = error.errors.get("save", "")
        if error.status == HTTPStatus.NOT_FOUND:
            return message_response(message, HTTPStatus.NOT_FOUND)
        return ElectionDeleteView(
            role, kind, number, _name_or_blank(kind, number), page_token, message
        ).render(error.status)
    # not allowed, 403
    except PermissionError:
        return _not_permitted("delete")
    # anything else is on us, log it and show the page again with a 503
    except Exception:
        logger.exception("Election delete failed: kind=%s", kind)
        return ElectionDeleteView(
            role,
            kind,
            number,
            _name_or_blank(kind, number),
            page_token,
            error=f"Unable to delete this {noun}. Check the list before retrying.",
        ).render(HTTPStatus.SERVICE_UNAVAILABLE)
    return ElectionResultView(role, kind, name, "deleted").render()
