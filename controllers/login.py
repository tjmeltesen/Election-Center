import html
import os
from datetime import datetime, timezone
from http import HTTPStatus

from controllers.base.rendering import render_page, template
from controllers.base.response import Response
from controllers.base.navigation import account_navigation
from models.users.account import Account
from models.users.user import User
from services.logger import get_logger
from services.internal import passwordSetupService
from services.security import hashing
from services.security import session as session_service
from services.security.rbac import check_permission
from services.security.submissionValidation import ALLOWED_ROLES

MAX_FAILED_ATTEMPTS = int(os.getenv("MAX_FAILED_ATTEMPTS", "3"))
LOCKOUT_MINUTES = int(os.getenv("LOCKOUT_MINUTES", "15"))
logger = get_logger(__name__)


_DUMMY_HASH = "scrypt$16384$8$1$828efcebf963dc5b131c15ab2677820e$99cdd60b17294b193512f940ddc6bc9784ba7041b950c6b651bfadb8dfd0b666994f8690d605116dfc63f72e42f3513f5786d62c5a1a11af53fc70c1929fb63d"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def login(email: str = "", password: str = "") -> Response:
    """Authenticate an account and choose restricted setup or ordinary access."""
    record = User.get_by_email(email)
    account = Account.get_by_id(record.user_id) if record else None
    if account is None or account.user is None or account.user_id is None:
        hashing.verify_password(password, _DUMMY_HASH)
        return credentials_incorrect_view(email)
    authentication_error = _password_authentication_error(
        account, account.user, password, email
    )
    if authentication_error is not None:
        return authentication_error
    if account.account_status != "Approved":
        return account_unapproved_view(account.account_status)
    if account.failed_attempts:
        account.clear_failed_logins()
    if account.must_change_password:
        return _password_setup_redirect(
            account.user_id, account.user.password_hash, email
        )
    if hashing.needs_rehash(account.user.password_hash):
        account.user.set_password(password)
    return show_voter_homepage_view(
        account.user.name,
        session_service.create_session(account.user_id),
        user_management=account.role.role_name == "Administrator",
        pending_requests=account.role.role_name in {"Administrator", "Poll Manager"},
    )


def _password_authentication_error(
    account: Account, record: User, password: str, email: str
) -> Response | None:
    now = _utc_now()
    if account.locked_until is not None:
        if account.locked_until > now:
            return account_lockout_view()
        account.clear_failed_logins()
    if record.password_matches(password):
        return None
    locked_until = account.record_failed_login(MAX_FAILED_ATTEMPTS, LOCKOUT_MINUTES)
    return (
        account_lockout_view()
        if locked_until is not None and locked_until > now
        else credentials_incorrect_view(email)
    )


def _password_setup_redirect(user_id: int, password_hash: str, email: str) -> Response:
    try:
        setup_token = passwordSetupService.start_password_setup(user_id, password_hash)
    except ValueError:
        logger.warning(
            "Password setup login rejected: temporary credentials no longer eligible"
        )
        return credentials_incorrect_view(email)
    return Response(
        status=HTTPStatus.SEE_OTHER,
        location="/password-setup",
        headers={
            "Cache-Control": "no-store",
            "Set-Cookie": session_service.cookie_header(
                "password_setup_token",
                setup_token,
                session_service.get_session_timeout() * 60,
            ),
        },
        cookies=[session_service.cookie_header("session_token", "", 0)],
    )


def logout(
    session_token: str | None = None, password_setup_token: str | None = None
) -> Response:
    """End user session and clear authentication cookie."""
    if session_token:
        session_service.revoke_session(session_token)
    if password_setup_token:
        session_service.revoke_session(password_setup_token)
    headers = {
        "Set-Cookie": session_service.cookie_header("session_token", "", 0),
    }
    response = render_page("login/logout.html", status=HTTPStatus.FOUND)
    response.location = "/login_form.html"
    response.headers = {**(response.headers or {}), **headers}
    response.cookies = [session_service.cookie_header("password_setup_token", "", 0)]
    return response


def login_form_view() -> Response:
    return Response(status=HTTPStatus.OK, body=_login_page())


def home(session_token: str | None = None) -> Response:
    """Return to the homepage using the current authenticated account."""
    account = session_service.get_session(session_token)
    role = str(account["role_name"]) if account else None
    denial = check_permission(role, ALLOWED_ROLES)
    if denial is not None:
        return denial
    assert account is not None
    return show_voter_homepage_view(
        str(account["name"]),
        user_management=role == "Administrator",
        pending_requests=role in {"Administrator", "Poll Manager"},
    )


def show_voter_homepage_view(
    name: str,
    token: str | None = None,
    *,
    user_management: bool = False,
    pending_requests: bool = False,
) -> Response:
    response = render_page(
        "login/home.html",
        navigation=account_navigation(
            "home",
            (
                "Administrator"
                if user_management
                else "Poll Manager" if pending_requests else "Voter"
            ),
        ),
        name=html.escape(name),
    )
    if token:
        response.headers = {
            **(response.headers or {}),
            "Set-Cookie": session_service.cookie_header("session_token", token),
        }
    return response


def credentials_incorrect_view(username: str) -> Response:
    logger.warning("Login rejected: reason=credentials_do_not_match")
    return Response(
        status=HTTPStatus.OK,
        body=_login_page("Incorrect username or password.", username),
    )


def account_lockout_view() -> Response:
    logger.warning("Login rejected: reason=failed_attempt_lockout")
    return Response(
        status=HTTPStatus.OK,
        body=_login_page(
            "This account is locked after too many failed attempts. Please try again later."
        ),
    )


def account_unapproved_view(status: str) -> Response:
    logger.warning("Login rejected: reason=account_status_does_not_allow_access")
    message = {
        "Denied": "Your account application has been denied.",
        "Suspended": "Your account is suspended.",
    }.get(
        status,
        "Your account is pending approval. Please wait for an administrator to review your registration.",
    )
    return Response(status=HTTPStatus.OK, body=_login_page(message))


def _login_page(message: str = "", email: str = "") -> bytes:
    page = template("login_form.html")
    return page.safe_substitute(
        message=html.escape(message),
        email=html.escape(email, quote=True),
        username=html.escape(email, quote=True),
    ).encode("utf-8")
