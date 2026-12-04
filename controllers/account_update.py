"""Authenticated personal-detail updates."""

from dataclasses import fields, asdict
from http import HTTPStatus

from sqlalchemy.exc import IntegrityError

from controllers.account_update_views import (
    AccountUpdateView,
    AccountUpdateInput,
    message_response,
)
from controllers.base.response import Response
from controllers.login import home
from models.dbservice import DBService
from models.precincts import assign_voter
from models.users.account import Account
from models.users.address import Address
from services.logger import get_logger
from services.security.hashing import validate_csrf_token
from services.security.session import get_session

logger = get_logger(__name__)


def account_settings_form(session_token: str | None = None) -> Response:
    if not session_token:
        return message_response("Sign in to continue.", HTTPStatus.UNAUTHORIZED)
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
    account = Account.get_by_id(sessiondict["user_id"])
    if account is None or account.user is None:
        return message_response("Account not found.", HTTPStatus.NOT_FOUND)
    submitted = _update_input(submission)

    if not account.user.password_matches(submitted.password):
        return AccountUpdateView(
            session_token,
            submitted,
            {"password": "Your password was incorrect."},
        ).render(HTTPStatus.UNAUTHORIZED)
    try:
        unexpected = set(submission) - {
            item.name for item in fields(AccountUpdateInput)
        }
        if unexpected:
            raise ValueError({"save": "Unexpected account field"})
        personal = {
            key: value if value or key not in {"phone", "dob"} else None
            for key, value in asdict(submitted).items()
            if key in submission and key in {"name", "email", "phone", "carrier", "dob"}
        }
        address_fields = {
            "street" if key == "address" else key: submission[key] or None
            for key in ("address", "zip_code", "zip_plus4")
            if key in submission
        }
        if address_fields.get("zip_plus4") and not (
            address_fields.get("zip_code")
            or (
                "zip_code" not in address_fields
                and (stored := Address.get_by_user_id(account.user.user_id)) is not None
                and stored.zip_code
            )
        ):
            raise ValueError({"zip_plus4": "Enter the five-digit ZIP code as well"})
        with DBService.transaction():
            account.user.update(**personal)
            if address_fields:
                address = Address.get_by_user_id(account.user.user_id)
                if address is None:
                    Address.create(user_id=account.user.user_id, **address_fields)
                else:
                    address.update(**address_fields)
                # UC01-FR06: a Voter moves to the precinct covering the new ZIP+4.
                assign_voter(account.user.user_id, actor_user_id=account.user.user_id)
    except ValueError as error:
        errors = (
            error.args[0]
            if error.args and isinstance(error.args[0], dict)
            else {"save": "Check your account information."}
        )
        if "street" in errors:
            errors["address"] = errors.pop("street")
        return AccountUpdateView(session_token, submitted, errors).render(
            HTTPStatus.BAD_REQUEST
        )
    except IntegrityError:
        return AccountUpdateView(
            session_token,
            submitted,
            {"save": "An account already uses this email or phone."},
        ).render(HTTPStatus.CONFLICT)
    except Exception as error:
        logger.error("Account update failed error_type=%s", type(error).__name__)
        return AccountUpdateView(
            session_token,
            submitted,
            {
                "save": "Unable to save this account. Check the account list before retrying."
            },
        ).render(HTTPStatus.SERVICE_UNAVAILABLE)
    return home(session_token)
