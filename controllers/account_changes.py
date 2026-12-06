"""Separate, CSRF-protected administrative role, status and precinct submissions."""

from collections.abc import Callable
from http import HTTPStatus

from controllers.base.response import Response
from controllers.base.view_helpers import message_response
from controllers.user_management import user_account_details, user_accounts
from controllers.user_management_views import SearchQuery
from models.precincts import PrecinctError
from services.internal import accountService, precinctService
from services.logger import get_logger
from services.security.hashing import validate_csrf_token

logger = get_logger(__name__)
PRECINCT_ACTION = "/users/account/precinct"


def role_submission(
    user_id: str = "",
    role_name: str = "",
    session_token: str | None = None,
    csrf_token: str = "",
    return_to: str = "",
) -> Response:
    return _save_change(
        user_id,
        role_name,
        session_token,
        csrf_token,
        "/users/account/role",
        accountService.change_role,
        return_to,
    )


def status_submission(
    user_id: str = "",
    account_status: str = "",
    session_token: str | None = None,
    csrf_token: str = "",
    return_to: str = "",
) -> Response:
    return _save_change(
        user_id,
        account_status,
        session_token,
        csrf_token,
        "/users/account/status",
        accountService.change_status,
        return_to,
    )


def precinct_submission(
    user_id: str = "",
    precinct_id: str = "",
    session_token: str | None = None,
    csrf_token: str = "",
    return_to: str = "",
) -> Response:
    def save(identifier: int, value: str, token: str | None) -> str:
        precinct = _identifier(value, "Select a precinct.") if value.strip() else None
        actor = precinctService.administrator(token)
        return precinctService.set_manager_precinct(actor, identifier, precinct)

    return _save_change(
        user_id,
        precinct_id,
        session_token,
        csrf_token,
        PRECINCT_ACTION,
        save,
        return_to,
    )


def _identifier(value: str, message: str) -> int:
    text = value.strip()
    if not (text.isascii() and text.isdecimal()) or not 0 < int(text) <= 2_147_483_647:
        raise ValueError(message)
    return int(text)


def _save_change(
    user_id: str,
    value: str,
    session_token: str | None,
    csrf_token: str,
    action_url: str,
    save: Callable[[int, str, str | None], bool | str],
    return_to: str = "",
) -> Response:
    if not validate_csrf_token(session_token, action_url, csrf_token):
        return message_response(
            "Invalid or expired form. Reload and try again.", HTTPStatus.FORBIDDEN
        )
    status = HTTPStatus.OK
    notice = ""
    try:
        identifier = _identifier(user_id, "Select an existing account.")
        outcome = save(identifier, value, session_token)
        if isinstance(outcome, str):
            notice = outcome
        else:
            notice = "saved" if outcome else "unchanged"
        message = (
            "Account change saved." if notice != "unchanged" else "Nothing changed."
        )
    except PermissionError as error:
        logger.warning(
            "Account change rejected: path=%s status=403 reason=not_authorized",
            action_url,
        )
        message, status = str(error), HTTPStatus.FORBIDDEN
    except PrecinctError as error:
        logger.warning(
            "Account change rejected: path=%s status=%s reason=precinct_rules",
            action_url,
            error.status.value,
        )
        message, status = str(error), error.status
    except ValueError as error:
        logger.warning(
            "Account change rejected: path=%s status=400 reason=invalid_input_or_account_state",
            action_url,
            exc_info=True,
        )
        message, status = str(error), HTTPStatus.BAD_REQUEST
    except Exception:
        logger.exception("Account change failed")
        message = (
            "Unable to save this account. Check its current details before retrying."
        )
        status = HTTPStatus.SERVICE_UNAVAILABLE
    if return_to or action_url == PRECINCT_ACTION:
        return _list_response(return_to, session_token, notice, message, status)
    return user_account_details(
        user_id=user_id,
        session_token=session_token,
        message=message,
        response_status=status,
    )


def _list_response(
    return_to: str,
    session_token: str | None,
    notice: str,
    message: str,
    status: HTTPStatus,
) -> Response:
    query, page = SearchQuery.from_encoded(return_to)
    if status == HTTPStatus.OK:
        return Response(
            status=HTTPStatus.SEE_OTHER,
            location=query.url("/users", page=page, notice=notice),
            headers={"Cache-Control": "no-store"},
        )
    return user_accounts(
        q=query.q,
        role=query.role,
        status=query.status,
        start_date=query.start_date,
        end_date=query.end_date,
        zip_code=query.zip_code,
        page=page,
        session_token=session_token,
        message=message,
        response_status=status,
    )
