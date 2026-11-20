"""Administrator account creation and credential-resend requests."""

from dataclasses import fields, asdict
from http import HTTPStatus

from controllers.account_update_views import (
    AccountCreationResultView,
    AccountUpdateView,
    AccountUpdateInput,
    message_response,
)
from controllers.base.response import Response
from controllers.login import home
from models.account_creation import (
    AccountCreationInput,
    AccountCreationValidationError,
)
from models.accountdata import AccountData
from models.userdata import UserData
from services.internal import accountCreationService
from services.logger import get_logger
from services.security.hashing import generate_csrf_token, validate_csrf_token
from services.security.session import get_session

logger = get_logger(__name__)


def account_settings_form(session_token: str | None = None) -> Response:
    if not session_token:
        return message_response("Sign in as an Administrator.", HTTPStatus.UNAUTHORIZED)
    return AccountUpdateView(session_token).render()


def _update_input(submission: dict[str, object]) -> AccountUpdateInput:
    account_fields: dict[str, str] = {}
    for attribute in fields(AccountUpdateInput):
        value = submission.get(attribute.name, "")
        account_fields[attribute.name] = value if isinstance(value, str) else ""
    return AccountUpdateInput(**account_fields)


def update_account_submission(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    if not session_token:
        return message_response("Sign in to continue.", HTTPStatus.UNAUTHORIZED)
    if not validate_csrf_token(session_token, "/account_settings", csrf_token):
        return message_response(
            "Invalid or expired form. Reload and try again.", HTTPStatus.FORBIDDEN
        )
    sessiondict = get_session(session_token)
    if sessiondict is None:
        return message_response("Sign in to continue.", HTTPStatus.UNAUTHORIZED)
    account = AccountData.get_by_id(sessiondict["user_id"])
    if account is None or account.user_record is None:
        return message_response("Account not found.", HTTPStatus.NOT_FOUND)
    input = _update_input(submission)
    print(input.name)

    if not account.user_record.password_matches(input.password):
        return AccountUpdateView(
            session_token,
            input,
            {"password": "Your password was incorrect."},
        ).render(HTTPStatus.UNAUTHORIZED)
    for attribute in fields(input):
        if hasattr(account.user_record, attribute.name):
            setattr(
                account.user_record, attribute.name, asdict(input).get(attribute.name)
            )
    print(account.user_record.name)
    try:
        account.user_record.update()
    except AccountCreationValidationError as error:
        return AccountUpdateView(session_token, input, error.errors).render(
            error.status
        )
    except PermissionError:
        return message_response(
            "Administrator access is required.", HTTPStatus.FORBIDDEN
        )
    except Exception as error:
        logger.error(f"Account creation failed error_type={type(error).__name__}")
        return AccountUpdateView(
            session_token,
            input,
            {
                "save": "Unable to save this account. Check the account list before retrying."
            },
        ).render(HTTPStatus.SERVICE_UNAVAILABLE)
    return home(session_token)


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
        result = accountCreationService.resend_credentials(identifier, session_token)
    except PermissionError:
        return message_response(
            "Administrator access is required.", HTTPStatus.FORBIDDEN
        )
    except ValueError:
        return message_response(
            "This account is not eligible for temporary-password resend.",
            HTTPStatus.BAD_REQUEST,
        )
    except Exception as error:
        logger.error(f"Credential resend failed error_type={type(error).__name__}")
        return message_response(
            "Unable to resend credentials. Return to the account list and try again.",
            HTTPStatus.SERVICE_UNAVAILABLE,
        )
    return AccountCreationResultView(
        result,
        generate_csrf_token(session_token, "/users/account/resend"),
        heading="Credential resend",
    ).render(HTTPStatus.OK)
