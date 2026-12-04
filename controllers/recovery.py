"""Recovery form responses and cookie-bound recovery submissions."""

from http import HTTPStatus
from datetime import timezone

from controllers.base.response import Response
from controllers.recovery_views import (
    CodeConfirmationView,
    NewPasswordView,
    RecoveryRequestView,
)
from models.users.recovery import Recovery
from models.users.account import Account
from models.users.user import User
from services.internal import recoveryService
from services.logger import get_logger
from services.security.hashing import generate_one_time_code, generate_token
from services.security.session import cookie_header
from services.security.submissionValidation import valid_identifier

logger = get_logger(__name__)


def recovery_controller() -> Response:
    return RecoveryRequestView().render()


def code_controller() -> Response:
    return CodeConfirmationView().render()


def new_password_controller() -> Response:
    return NewPasswordView().render()


def submit_recovery(identifier: str = "") -> Response:
    if not valid_identifier(identifier):
        logger.warning(
            "Recovery rejected: status=400 field=identifier reason=invalid_email_or_phone"
        )
        return RecoveryRequestView(
            "Enter a valid email address or a 10-digit phone number.", identifier
        ).render(HTTPStatus.BAD_REQUEST)
    user = (
        User.get_by_email(identifier)
        if "@" in identifier
        else User.get_by_phone(identifier)
    )
    account = Account.get_by_id(user.user_id) if user else None
    if user is None or account is None or account.account_status != "Approved":
        logger.warning("Recovery rejected: status=400 reason=account_not_found")
        return RecoveryRequestView(
            "Unable to start recovery for these account details.", identifier
        ).render(HTTPStatus.BAD_REQUEST)

    phone = user.phone
    carrier = user.carrier
    if "@" not in identifier and (phone is None or carrier is None):
        logger.warning("Recovery rejected: status=400 reason=missing_phone_or_carrier")
        return RecoveryRequestView(
            "Unable to start recovery for these account details.", identifier
        ).render(HTTPStatus.BAD_REQUEST)

    code, code_hash, expires_at = generate_one_time_code()
    token, token_hash = generate_token()
    Recovery.create(
        user_id=user.user_id,
        code_hash=code_hash,
        session_token_hash=token_hash,
        expires_at=expires_at.astimezone(timezone.utc).replace(tzinfo=None),
    )
    if "@" in identifier:
        recoveryService.send_recovery_email(user.email, code)
    else:
        assert phone is not None and carrier is not None
        recoveryService.send_recovery_sms(phone, carrier, code)
    logger.log_security_event("PASSWORD_RECOVERY_REQUEST", identifier, "SUCCESS")
    return Response(
        status=HTTPStatus.SEE_OTHER,
        location="/code_confirmation.html",
        headers={"Set-Cookie": cookie_header("recovery_token", token, 600)},
    )


def one_time_code_validation(
    code: str = "", recovery_token: str | None = None
) -> Response:
    try:
        Recovery.validate_recovery_code(recovery_token, code)
    except ValueError:
        logger.warning(
            "Recovery code rejected: status=400 reason=invalid_code_or_session"
        )
        return CodeConfirmationView(
            "Invalid or expired code. Try again or request a new code."
        ).render(HTTPStatus.BAD_REQUEST)
    return Response(status=HTTPStatus.SEE_OTHER, location="/new_password.html")


def new_password_submission(
    new_password: str = "",
    confirmed_password: str = "",
    recovery_token: str | None = None,
) -> Response:
    try:
        user_id = recoveryService.reset_password(
            new_password, confirmed_password, recovery_token
        )
    except ValueError:
        logger.warning(
            "Password reset rejected: status=400 reason=password_or_recovery_session_validation_failed"
        )
        return NewPasswordView(
            "Passwords must match and contain at least 7 characters. If your recovery session expired, request a new code."
        ).render(HTTPStatus.BAD_REQUEST)
    logger.log_security_event("PASSWORD_RESET", str(user_id), "SUCCESS")
    return Response(
        status=HTTPStatus.SEE_OTHER,
        location="/login_form.html",
        headers={"Set-Cookie": cookie_header("recovery_token", "", 0)},
    )
