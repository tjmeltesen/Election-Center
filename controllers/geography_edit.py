from http import HTTPStatus

from controllers.account_creation_views import message_response
from controllers.base.response import Response
from controllers.geography_edit_views import GeographyFormView, GeographyResultView
from models.geography import (
    GEOGRAPHY_CREATE_LEVELS,
    GEOGRAPHY_EDIT_LEVELS,
    GEOGRAPHY_LEVELS,
    GEOGRAPHY_ROLES,
)
from models.geography_input import GeographyInput, GeographyValidationError
from services.internal import geographyService
from services.logger import get_logger
from services.security import session
from services.security.geographyValidation import valid_parent_id
from services.security.hashing import generate_csrf_token, validate_csrf_token
from services.security.rbac import check_permission

# make a logger named after this file
logger = get_logger(__name__)

# the url the add form posts to, the csrf token is tied to it
FORM_PATH = "/geography/new"

# the url the edit form posts to, it has its own csrf token
EDIT_PATH = "/geography/edit"


# looks up who's logged in from their cookie and gives back their role
# if the lookup fails, log it with its traceback and treat them as logged out
def _current_role(session_token: str | None) -> str | None:
    try:
        account = session.get_session(session_token)
    except Exception:
        logger.exception("Geography session lookup failed")
        return None
    return str(account["role_name"]) if account else None


# pulls one text field out of what the form sent
# anything that isn't text counts as blank
def _text(submission: dict[str, object], name: str) -> str:
    value = submission.get(name, "")
    return value if isinstance(value, str) else ""


# the same, but a field that wasn't sent at all stays None
# blank and missing mean different things for the constituency
# anything that isn't text also counts as missing, so it can never clear a mapping
def _optional_text(submission: dict[str, object], name: str) -> str | None:
    value = submission.get(name)
    return value if isinstance(value, str) else None


# the lowercase name of a level, like "county", for messages
def _noun(level: str) -> str:
    return GEOGRAPHY_LEVELS[level].lower()


# the 400 page for a level that can't be added or edited yet
# the warning has the field name only, never the value they sent
def _unsupported_level() -> Response:
    logger.warning(
        "Geography form rejected: status=400 field=level reason=unsupported_level"
    )
    return message_response(
        "Select a supported geographic level.", HTTPStatus.BAD_REQUEST
    )


# turns the unit id from the url or form into a number
# it has to be a positive whole number
# a bad one logs the field name only, never the value they sent
def _unit_id(value: str) -> int:
    if value.isascii() and value.isdecimal() and len(value) <= 10 and int(value) > 0:
        return int(value)
    logger.warning(
        "Geography edit rejected: status=400 field=unit_id "
        "reason=expected_positive_integer"
    )
    raise ValueError("Invalid unit id")


# the 400 page for a unit id that isn't a real number
def _bad_unit_id(level: str) -> Response:
    return message_response(
        f"Select an existing {_noun(level)} to edit.", HTTPStatus.BAD_REQUEST
    )


# the 503 page for a form that couldn't be loaded
def _load_failed(level: str, what: str) -> Response:
    logger.exception("Geography %s lookup failed: level=%s", what, level)
    return message_response(
        (
            f"Unable to load this {_noun(level)}. Please try again."
            if what == "edit form"
            else "Unable to load this form. Please try again."
        ),
        HTTPStatus.SERVICE_UNAVAILABLE,
    )


# the dropdown choices for a level's parent, for a form that's being shown again
# this runs while handling another problem, so a failure here is logged and ignored
def _choices_or_empty(level: str) -> list[tuple[int, str]]:
    try:
        return geographyService.parent_choices(level)
    except Exception:
        logger.exception("Geography parent choices lookup failed: level=%s", level)
        return []


# the constituency choices for an edit form that's being shown again
# this runs while handling another problem, so a failure here is logged and ignored
def _mapping_or_empty(level: str, unit_id: int) -> list[tuple[int, str]]:
    try:
        return geographyService.mapping_choices(level, unit_id)
    except Exception:
        logger.exception("Geography mapping choices lookup failed: level=%s", level)
        return []


# the line about what depends on a unit, for an edit form that's being shown again
# this runs while handling another problem, so a failure here is logged and ignored
def _note_or_empty(level: str, unit_id: int) -> str:
    try:
        return geographyService.dependency_note(level, unit_id)
    except Exception:
        logger.exception("Geography dependency lookup failed: level=%s", level)
        return ""


# the parent a unit is stored under, for an edit form that's being shown again
# the form never posts the parent, so it's read from the database
# this runs while handling another problem, so a failure here is logged and ignored
def _stored_parent_id(level: str, unit_id: int) -> str:
    try:
        stored = geographyService.load_unit(level, unit_id)
    except Exception:
        logger.exception("Geography parent lookup failed: level=%s", level)
        return ""
    return stored.parent_id if stored is not None else ""


# the add form, GET /geography/new
# level = which kind of unit to add, can be blank
# parent_id = a parent to start with, like the state picked in the County filter
# session_token = their login cookie, the server adds it
def geography_form(
    level: str = "", parent_id: str = "", session_token: str | None = None
) -> Response:
    # get their role
    # ask the checker if that role is allowed
    # if not, send its 401/403 page
    role = _current_role(session_token)
    denial = check_permission(role, GEOGRAPHY_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    # only the levels that can be added get a form
    if level not in GEOGRAPHY_CREATE_LEVELS:
        return _unsupported_level()
    # load the dropdown choices, if that fails show a 503
    try:
        choices = geographyService.parent_choices(level)
    except Exception:
        return _load_failed(level, "form")
    # show an empty form with a fresh csrf token
    # a parent that isn't a real number is ignored, nothing is selected
    picked = parent_id if valid_parent_id(parent_id) else ""
    return GeographyFormView(
        role,
        level,
        generate_csrf_token(session_token, FORM_PATH),
        GeographyInput(parent_id=picked),
        parent_choices=choices,
    ).render()


# saves what the add form sent, POST /geography/new
# csrf_token = the hidden token from the form
# submission = every other field the form sent
def geography_submission(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    # same role check as the form
    role = _current_role(session_token)
    denial = check_permission(role, GEOGRAPHY_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    # the csrf token has to match this login and this url
    if not validate_csrf_token(session_token, FORM_PATH, csrf_token):
        return message_response(
            "Invalid or expired form. Reload and try again.", HTTPStatus.FORBIDDEN
        )
    # only the levels that can be added get saved
    level = _text(submission, "level")
    if level not in GEOGRAPHY_CREATE_LEVELS:
        return _unsupported_level()
    # keep what they typed so a failed save can show it again
    data = GeographyInput(
        name=_text(submission, "name"),
        code=_text(submission, "code"),
        parent_id=_text(submission, "parent_id"),
    )
    form_token = generate_csrf_token(session_token, FORM_PATH)
    try:
        saved_name = geographyService.create_unit(level, data, session_token)
    # bad or duplicate input, show the form again with the messages
    # the log has the field names and messages, never what they typed
    except GeographyValidationError as error:
        logger.warning(
            "Geography save rejected: level=%s status=%s field_errors=%s",
            level,
            error.status,
            error.errors,
        )
        return GeographyFormView(
            role,
            level,
            form_token,
            data,
            error.errors,
            parent_choices=_choices_or_empty(level),
        ).render(error.status)
    # the service says they aren't allowed, send a 403
    except PermissionError:
        logger.warning("Geography save rejected: status=403 reason=role_not_permitted")
        return message_response(
            "Administrator or Poll Manager access is required.", HTTPStatus.FORBIDDEN
        )
    # anything else is our problem
    # log it with its traceback and show the form again with a 503
    except Exception:
        logger.exception("Geography save failed: level=%s", level)
        errors = {
            "save": f"Unable to save this {_noun(level)}. Check the list before retrying."
        }
        return GeographyFormView(
            role,
            level,
            form_token,
            data,
            errors,
            parent_choices=_choices_or_empty(level),
        ).render(HTTPStatus.SERVICE_UNAVAILABLE)
    # it saved, show the success page
    return GeographyResultView(role, level, saved_name).render()


# the edit form, GET /geography/edit
# level = which kind of unit to edit
# unit_id = which one, the id from the Edit link
# session_token = their login cookie, the server adds it
def geography_edit_form(
    level: str = "", unit_id: str = "", session_token: str | None = None
) -> Response:
    # same role check as the add form
    role = _current_role(session_token)
    denial = check_permission(role, GEOGRAPHY_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    # only the levels that can be edited get a form
    if level not in GEOGRAPHY_EDIT_LEVELS:
        return _unsupported_level()
    try:
        number = _unit_id(unit_id)
    except ValueError:
        return _bad_unit_id(level)
    # load the unit so the form starts with its current values
    # if the lookup fails, log it with its traceback and show a 503
    try:
        stored = geographyService.load_unit(level, number)
        choices = geographyService.parent_choices(level)
        mapping = geographyService.mapping_choices(level, number)
        note = geographyService.dependency_note(level, number)
    except Exception:
        return _load_failed(level, "edit form")
    if stored is None:
        logger.warning("Geography edit rejected: status=404 reason=unit_not_found")
        return message_response(
            f"This {_noun(level)} no longer exists.", HTTPStatus.NOT_FOUND
        )
    # show the form filled in, with a fresh csrf token for the edit url
    return GeographyFormView(
        role,
        level,
        generate_csrf_token(session_token, EDIT_PATH),
        stored,
        unit_id=number,
        parent_choices=choices,
        mapping_choices=mapping,
        dependency_note=note,
    ).render()


# saves what the edit form sent, POST /geography/edit
# csrf_token = the hidden token from the form
# submission = every other field the form sent, including the unit id
def geography_edit_submission(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    # same role check as the form
    role = _current_role(session_token)
    denial = check_permission(role, GEOGRAPHY_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    # the csrf token has to match this login and the edit url
    if not validate_csrf_token(session_token, EDIT_PATH, csrf_token):
        return message_response(
            "Invalid or expired form. Reload and try again.", HTTPStatus.FORBIDDEN
        )
    # only the levels that can be edited get saved
    level = _text(submission, "level")
    if level not in GEOGRAPHY_EDIT_LEVELS:
        return _unsupported_level()
    try:
        number = _unit_id(_text(submission, "unit_id"))
    except ValueError:
        return _bad_unit_id(level)
    # keep what they typed so a failed save can show it again
    data = GeographyInput(
        name=_text(submission, "name"),
        code=_text(submission, "code"),
        parent_id=_text(submission, "parent_id"),
        constituency_id=_optional_text(submission, "constituency_id"),
    )
    form_token = generate_csrf_token(session_token, EDIT_PATH)
    try:
        saved_name, changed = geographyService.update_unit(
            level, number, data, session_token
        )
    # bad or duplicate input, show the form again with the messages
    # a unit that's gone gets a plain 404 page, there's nothing left to edit
    # the log has the field names and messages, never what they typed
    except GeographyValidationError as error:
        logger.warning(
            "Geography edit rejected: level=%s status=%s field_errors=%s",
            level,
            error.status,
            error.errors,
        )
        if error.status == HTTPStatus.NOT_FOUND:
            return message_response(
                error.errors.get("save", f"This {_noun(level)} no longer exists."),
                HTTPStatus.NOT_FOUND,
            )
        shown = GeographyInput(
            data.name,
            data.code,
            _stored_parent_id(level, number),
            data.constituency_id,
        )
        return GeographyFormView(
            role,
            level,
            form_token,
            shown,
            error.errors,
            number,
            _choices_or_empty(level),
            _mapping_or_empty(level, number),
            dependency_note=_note_or_empty(level, number),
        ).render(error.status)
    # the service says they aren't allowed, send a 403
    except PermissionError:
        logger.warning("Geography edit rejected: status=403 reason=role_not_permitted")
        return message_response(
            "Administrator or Poll Manager access is required.", HTTPStatus.FORBIDDEN
        )
    # anything else is our problem
    # log it with its traceback and show the form again with a 503
    except Exception:
        logger.exception("Geography edit failed: level=%s", level)
        errors = {
            "save": f"Unable to save this {_noun(level)}. Check the list before retrying."
        }
        shown = GeographyInput(
            data.name,
            data.code,
            _stored_parent_id(level, number),
            data.constituency_id,
        )
        return GeographyFormView(
            role,
            level,
            form_token,
            shown,
            errors,
            number,
            _choices_or_empty(level),
            _mapping_or_empty(level, number),
            dependency_note=_note_or_empty(level, number),
        ).render(HTTPStatus.SERVICE_UNAVAILABLE)
    # it saved, say whether anything actually changed
    return GeographyResultView(
        role, level, saved_name, "updated" if changed else "unchanged"
    ).render()
