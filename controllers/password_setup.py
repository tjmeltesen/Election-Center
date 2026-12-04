"""Restricted password-setup requests using cookies."""

from http import HTTPStatus

from controllers.account_creation_views import PasswordSetupView
from controllers.base.view_helpers import message_response
from controllers.base.response import Response
from services.internal import passwordSetupService
from services.logger import get_logger
from services.security import session
from services.security.hashing import generate_csrf_token, validate_csrf_token

logger = get_logger(__name__)


def password_setup_form(password_setup_token: str | None = None) -> Response:
    try:
        setup_session = session.get_setup_session(password_setup_token)
    except Exception:
        logger.exception("Password setup lookup failed")
        return message_response(
            "Password setup is temporarily unavailable.", HTTPStatus.SERVICE_UNAVAILABLE
        )
    if setup_session is None:
        logger.warning(
            "Password setup rejected: status=401 reason=missing_invalid_or_expired_session"
        )
        return message_response(
            "Sign in with your temporary password to set up your account.",
            HTTPStatus.UNAUTHORIZED,
        )
    return PasswordSetupView(
        generate_csrf_token(password_setup_token, "/password-setup")
    ).render()


def password_setup_submission(
    new_password: str = "",
    confirmed_password: str = "",
    password_setup_token: str | None = None,
    csrf_token: str = "",
) -> Response:
    if not validate_csrf_token(password_setup_token, "/password-setup", csrf_token):
        return message_response(
            "Invalid or expired form. Sign in and try again.", HTTPStatus.FORBIDDEN
        )
    try:
        passwordSetupService.complete_password_setup(
            password_setup_token, new_password, confirmed_password
        )
    except (ValueError, PermissionError):
        logger.warning(
            "Password setup rejected: status=400 reason=password_or_session_validation_failed"
        )
        return PasswordSetupView(
            generate_csrf_token(password_setup_token, "/password-setup"),
            "Use matching passwords of at least 7 characters, different from your temporary password. If setup expired, sign in again.",
        ).render(HTTPStatus.BAD_REQUEST)
    except Exception:
        logger.exception("Password setup save failed")
        return PasswordSetupView(
            generate_csrf_token(password_setup_token, "/password-setup"),
            "Unable to confirm your password was saved. Sign in again; use password recovery if needed.",
        ).render(HTTPStatus.SERVICE_UNAVAILABLE)
    return Response(
        status=HTTPStatus.SEE_OTHER,
        location="/login_form.html",
        headers={
            "Cache-Control": "no-store",
            "Set-Cookie": session.cookie_header("password_setup_token", "", 0),
        },
    )
