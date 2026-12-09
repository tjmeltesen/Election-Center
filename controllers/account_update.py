"""Authenticated personal-detail updates."""

from dataclasses import fields
from http import HTTPStatus

from sqlalchemy.exc import IntegrityError

from controllers.account_update_views import (
    PROFILE_EDIT_FIELDS,
    AccountUpdateView,
    AccountUpdateInput,
    message_response,
)
from controllers.base.response import Response
from models.dbservice import DBService
from models.precincts import assign_voter, snapshot_started
from models.users.account import Account
from models.users.address import Address
from services.logger import get_logger
from services.security.hashing import validate_csrf_token
from services.security.session import cookie_header, get_session
from services.security.submissionValidation import valid_password

logger = get_logger(__name__)


def account_settings_form(session_token: str | None = None, edit: str = "") -> Response:
    if not session_token:
        return message_response("Sign in to continue.", HTTPStatus.UNAUTHORIZED)
    if edit and edit not in PROFILE_EDIT_FIELDS:
        return message_response(
            "Choose a profile section to edit.", HTTPStatus.BAD_REQUEST
        )
    return AccountUpdateView(session_token, section=edit).render()


def _update_input(submission: dict[str, object]) -> AccountUpdateInput:
    account_fields: dict[str, str] = {}
    for attribute in fields(AccountUpdateInput):
        value = submission.get(attribute.name, "")
        account_fields[attribute.name] = value if isinstance(value, str) else ""
    return AccountUpdateInput(**account_fields)


def _save_address(user_id: int, submitted: AccountUpdateInput) -> None:
    if not submitted.address:
        raise ValueError({"address": "Enter the new street address."})
    if not submitted.zip_code:
        raise ValueError({"zip_code": "Enter the new five-digit ZIP code."})
    values = {
        "street": submitted.address,
        "zip_code": submitted.zip_code,
        "zip_plus4": submitted.zip_plus4 or None,
    }
    address = Address.get_by_user_id(user_id)
    snapshot_started()
    if address is None:
        Address.create(user_id=user_id, **values)
    else:
        address.update(**values)
    assign_voter(user_id, actor_user_id=user_id)


def update_account_submission(
    session_token: str | None = None,
    csrf_token: str = "",
    section: str = "",
    **submission: object,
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
    if section not in PROFILE_EDIT_FIELDS:
        return message_response(
            "Choose a profile section to edit.", HTTPStatus.BAD_REQUEST
        )
    user_id: int = sessiondict["user_id"]
    submitted = _update_input(submission)
    changing_password = section == "password"
    section_fields = PROFILE_EDIT_FIELDS[section]
    try:
        if set(submission) - {"password", *section_fields}:
            raise ValueError(
                {"save": "Only fields in this profile section can be changed here."}
            )
        with DBService.credential_lock(user_id), DBService.transaction():
            if changing_password and get_session(session_token) is None:
                return message_response("Sign in to continue.", HTTPStatus.UNAUTHORIZED)
            account = Account.get_by_id(user_id)
            if account is None or account.user is None:
                return message_response("Account not found.", HTTPStatus.NOT_FOUND)
            if not account.user.password_matches(submitted.password):
                return AccountUpdateView(
                    session_token,
                    section,
                    submitted,
                    {"password": "Your password was incorrect."},
                ).render(HTTPStatus.UNAUTHORIZED)
            if changing_password:
                if not valid_password(
                    submitted.new_password, submitted.confirm_password
                ):
                    raise ValueError(
                        {
                            "new_password": "New passwords must match and contain at least 7 characters."
                        }
                    )
                Account.replace_credentials(
                    user_id, account.user.hash_for_storage(submitted.new_password)
                )
            elif section == "address":
                _save_address(user_id, submitted)
            else:
                personal = {
                    key: getattr(submitted, key)
                    for key in section_fields
                    if key in submission
                }
                if "phone" in personal:
                    personal["phone"] = personal["phone"] or None
                account.user.update(**personal)
    except ValueError as error:
        errors = (
            error.args[0]
            if error.args and isinstance(error.args[0], dict)
            else {"save": "Check your account information."}
        )
        if "street" in errors:
            errors["address"] = errors.pop("street")
        return AccountUpdateView(session_token, section, submitted, errors).render(
            HTTPStatus.BAD_REQUEST
        )
    except IntegrityError:
        return AccountUpdateView(
            session_token,
            section,
            submitted,
            {"save": "An account already uses this email or phone."},
        ).render(HTTPStatus.CONFLICT)
    except Exception as error:
        logger.error("Account update failed error_type=%s", type(error).__name__)
        return AccountUpdateView(
            session_token,
            section,
            submitted,
            {"save": "Unable to save changes. Please try again."},
        ).render(HTTPStatus.SERVICE_UNAVAILABLE)
    if changing_password:
        return Response(
            status=HTTPStatus.SEE_OTHER,
            location="/login_form.html",
            cookies=[cookie_header("session_token", "", 0)],
        )
    return Response(status=HTTPStatus.SEE_OTHER, location="/account_settings")
