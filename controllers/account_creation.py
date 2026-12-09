"""Administrator account creation and credential-resend requests."""

from http import HTTPStatus

from controllers.account_creation_views import (
    AccountCreationResultView,
    AccountCreationView,
    message_response,
)
from controllers.base.response import Response
from controllers.base.view_helpers import session_role
from services.internal import accountService
from services.internal.accountService import AccountCreationValidationError
from models.users.account import PRIVILEGED_ACCOUNT_DENIED
from services.logger import get_logger
from services.security.hashing import generate_csrf_token, validate_csrf_token

logger = get_logger(__name__)


def creation_form(session_token: str | None = None) -> Response:
    if not session_token:
        logger.warning(
            "Account creation form rejected: status=401 reason=session_required"
        )
        return message_response(
            "Sign in as an Administrator or Poll Manager.", HTTPStatus.UNAUTHORIZED
        )
    return AccountCreationView(
        generate_csrf_token(session_token, "/users/create"),
        viewer_role=session_role(session_token),
    ).render()


def create_account_submission(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    if not validate_csrf_token(session_token, "/users/create", csrf_token):
        return message_response(
            "Invalid or expired form. Reload and try again.", HTTPStatus.FORBIDDEN
        )
    account = submission
    try:
        result = accountService.create_account(account, session_token)
    except AccountCreationValidationError as error:
        logger.warning(
            "Account creation rejected: status=%s field_errors=%s",
            error.status,
            error.errors,
        )
        return AccountCreationView(
            generate_csrf_token(session_token, "/users/create"),
            account,
            error.errors,
            viewer_role=session_role(session_token),
        ).render(error.status)
    except PermissionError as error:
        logger.warning("Account creation rejected: status=403 reason=manager_required")
        return message_response(_permission_message(error), HTTPStatus.FORBIDDEN)
    except Exception:
        logger.exception("Account creation failed")
        return AccountCreationView(
            generate_csrf_token(session_token, "/users/create"),
            account,
            {
                "save": "Unable to save this account. Check the account list before retrying."
            },
            viewer_role=session_role(session_token),
        ).render(HTTPStatus.SERVICE_UNAVAILABLE)
    return AccountCreationResultView(
        result,
        generate_csrf_token(session_token, "/users/account/resend"),
        viewer_role=session_role(session_token),
    ).render()


def resend_submission(
    user_id: str = "", session_token: str | None = None, csrf_token: str = ""
) -> Response:
    if not validate_csrf_token(session_token, "/users/account/resend", csrf_token):
        return message_response(
            "Invalid or expired form. Reload and try again.", HTTPStatus.FORBIDDEN
        )
    try:
        identifier = int(user_id)
        if identifier <= 0:
            raise ValueError("Invalid account ID")
        result = accountService.resend_credentials(identifier, session_token)
    except PermissionError as error:
        logger.warning("Credential resend rejected: status=403 reason=manager_required")
        return message_response(_permission_message(error), HTTPStatus.FORBIDDEN)
    except ValueError:
        logger.warning(
            "Credential resend rejected: status=400 reason=invalid_id_or_ineligible_account",
            exc_info=True,
        )
        return message_response(
            "This account is not eligible for temporary-password resend.",
            HTTPStatus.BAD_REQUEST,
        )
    except Exception:
        logger.exception("Credential resend failed")
        return message_response(
            "Unable to resend credentials. Return to the account list and try again.",
            HTTPStatus.SERVICE_UNAVAILABLE,
        )
    return AccountCreationResultView(
        result,
        generate_csrf_token(session_token, "/users/account/resend"),
        heading="Credential resend",
        viewer_role=session_role(session_token),
    ).render(HTTPStatus.OK)


def _permission_message(error: PermissionError) -> str:
    """Explain a role restriction; keep other authorization failures generic."""
    if str(error) == PRIVILEGED_ACCOUNT_DENIED:
        return PRIVILEGED_ACCOUNT_DENIED
    return "Administrator or Poll Manager access is required."
