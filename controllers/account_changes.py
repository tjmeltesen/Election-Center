"""Separate, CSRF-protected administrative role and status submissions."""

from collections.abc import Callable
from http import HTTPStatus

from controllers.base.response import Response
from controllers.account_creation_views import message_response
from controllers.user_management import user_account_details
from services.internal import accountChangeService
from services.logger import get_logger
from services.security.hashing import validate_csrf_token

logger = get_logger(__name__)


def role_submission(
    user_id: str = "",
    role_name: str = "",
    session_token: str | None = None,
    csrf_token: str = "",
) -> Response:
    return _save_change(
        user_id,
        role_name,
        session_token,
        csrf_token,
        "/users/account/role",
        accountChangeService.change_role,
    )


def status_submission(
    user_id: str = "",
    account_status: str = "",
    session_token: str | None = None,
    csrf_token: str = "",
) -> Response:
    return _save_change(
        user_id,
        account_status,
        session_token,
        csrf_token,
        "/users/account/status",
        accountChangeService.change_status,
    )


def _save_change(
    user_id: str,
    value: str,
    session_token: str | None,
    csrf_token: str,
    action_url: str,
    save: Callable[[int, str, str | None], bool],
) -> Response:
    if not validate_csrf_token(session_token, action_url, csrf_token):
        return message_response(
            "Invalid or expired form. Reload and try again.", HTTPStatus.FORBIDDEN
        )
    status = HTTPStatus.OK
    try:
        identifier = int(user_id)
        if identifier <= 0:
            raise ValueError("Select an existing account.")
        changed = save(identifier, value, session_token)
        message = "Account change saved." if changed else "Nothing changed."
    except PermissionError as error:
        logger.warning(
            "Account change rejected: path=%s status=403 reason=not_authorized",
            action_url,
        )
        message, status = str(error), HTTPStatus.FORBIDDEN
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
    return user_account_details(
        user_id=user_id,
        session_token=session_token,
        message=message,
        response_status=status,
    )
