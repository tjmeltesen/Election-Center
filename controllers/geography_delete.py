from http import HTTPStatus

from controllers.account_creation_views import message_response
from controllers.base.response import Response
from controllers.geography_delete_views import GeographyDeleteView
from controllers.geography_edit import (
    _bad_unit_id,
    _current_role,
    _noun,
    _text,
    _unit_id,
    _unsupported_level,
)
from controllers.geography_edit_views import GeographyResultView
from models.geography import GEOGRAPHY_DELETE_LEVELS, GEOGRAPHY_ROLES
from models.geography_input import GeographyValidationError
from services.internal import geographyService
from services.logger import get_logger
from services.security.hashing import generate_csrf_token, validate_csrf_token
from services.security.rbac import check_permission

# make a logger named after this file
logger = get_logger(__name__)

# the url the delete form posts to, the csrf token is tied to it
DELETE_PATH = "/geography/delete"


# the unit's name for a delete page that's being shown again
# this runs while handling another problem, so a failure here is logged and ignored
def _name_or_blank(level: str, unit_id: int) -> str:
    try:
        stored = geographyService.load_unit(level, unit_id)
    except Exception:
        logger.exception("Geography name lookup failed: level=%s", level)
        return ""
    return stored.name if stored is not None else ""


# the delete page, GET /geography/delete
# level = which kind of unit to delete
# unit_id = which one, the id from the Edit page
# session_token = their login cookie, the server adds it
# a unit with dependents gets a warning and no delete button
def geography_delete_form(
    level: str = "", unit_id: str = "", session_token: str | None = None
) -> Response:
    # get their role
    # ask the checker if that role is allowed
    # if not, send its 401/403 page
    role = _current_role(session_token)
    denial = check_permission(role, GEOGRAPHY_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    if level not in GEOGRAPHY_DELETE_LEVELS:
        return _unsupported_level()
    try:
        number = _unit_id(unit_id)
    except ValueError:
        return _bad_unit_id(level)
    # load the unit and what depends on it
    # if the lookup fails, log it with its traceback and show a 503
    try:
        stored = geographyService.load_unit(level, number)
        blocked = geographyService.delete_blocker(level, number) if stored else None
    except Exception:
        logger.exception("Geography delete page lookup failed: level=%s", level)
        return message_response(
            f"Unable to load this {_noun(level)}. Please try again.",
            HTTPStatus.SERVICE_UNAVAILABLE,
        )
    if stored is None:
        logger.warning("Geography delete rejected: status=404 reason=unit_not_found")
        return message_response(
            f"This {_noun(level)} no longer exists.", HTTPStatus.NOT_FOUND
        )
    return GeographyDeleteView(
        role,
        level,
        number,
        stored.name,
        generate_csrf_token(session_token, DELETE_PATH),
        blocked or "",
    ).render()


# deletes what the delete page asked for, POST /geography/delete
# csrf_token = the hidden token from the form
# submission = every other field the form sent, including the level and unit id
def geography_delete_submission(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    # same role check as the page
    role = _current_role(session_token)
    denial = check_permission(role, GEOGRAPHY_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    # the csrf token has to match this login and the delete url
    if not validate_csrf_token(session_token, DELETE_PATH, csrf_token):
        return message_response(
            "Invalid or expired form. Reload and try again.", HTTPStatus.FORBIDDEN
        )
    level = _text(submission, "level")
    if level not in GEOGRAPHY_DELETE_LEVELS:
        return _unsupported_level()
    try:
        number = _unit_id(_text(submission, "unit_id"))
    except ValueError:
        return _bad_unit_id(level)
    page_token = generate_csrf_token(session_token, DELETE_PATH)
    try:
        name = geographyService.delete_unit(level, number, session_token)
    # a unit that's gone gets a plain 404 page, there's nothing left to delete
    # a unit with dependents gets the page again with the warning, a 409
    # the log has the field names and status, never what they typed
    except GeographyValidationError as error:
        logger.warning(
            "Geography delete rejected: level=%s status=%s field_errors=%s",
            level,
            error.status,
            error.errors,
        )
        message = error.errors.get("save", "")
        if error.status == HTTPStatus.NOT_FOUND:
            return message_response(message, HTTPStatus.NOT_FOUND)
        return GeographyDeleteView(
            role, level, number, _name_or_blank(level, number), page_token, message
        ).render(error.status)
    # the service says they aren't allowed, send a 403
    except PermissionError:
        logger.warning(
            "Geography delete rejected: status=403 reason=role_not_permitted"
        )
        return message_response(
            "Administrator or Poll Manager access is required.", HTTPStatus.FORBIDDEN
        )
    # anything else is our problem
    # log it with its traceback and show the page again with a 503, they can retry
    except Exception:
        logger.exception("Geography delete failed: level=%s", level)
        return GeographyDeleteView(
            role,
            level,
            number,
            _name_or_blank(level, number),
            page_token,
            error=f"Unable to delete this {_noun(level)}. Check the list before retrying.",
        ).render(HTTPStatus.SERVICE_UNAVAILABLE)
    return GeographyResultView(role, level, name, "deleted").render()
