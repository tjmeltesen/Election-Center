import html
from datetime import datetime, timezone
from pathlib import Path
from string import Template
from controllers.base.response import Response
from models.userdata import UserData
from services.security import hashing

MAX_FAILED_ATTEMPTS = 5
LOCKOUT_MINUTES = 15

_LOGIN_FORM = Path(__file__).resolve().parent.parent / "views" / "login_form.html"

_DUMMY_HASH = hashing.hash_password("not-a-real-password")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def login(username: str, password: str) -> bytes:
    """Check a login attempt and return the page to show."""
    user = UserData.get_user(username)
    if user is None:
        hashing.verify_password(password, _DUMMY_HASH)
        return credentials_incorrect_view(username)

    now = _utc_now()
    if user.locked_until is not None:
        if user.locked_until > now:
            return account_lockout_view()
        user.clear_failed_logins()  

    if not user.password_matches(password):
        locked_until = user.record_failed_login(MAX_FAILED_ATTEMPTS, LOCKOUT_MINUTES)
        if locked_until is not None and locked_until > now:
            return account_lockout_view()
        return credentials_incorrect_view(username)

    if user.failed_attempts:
        user.clear_failed_logins()
    if hashing.needs_rehash(user.password_hash):
        user.set_password(password) 

    return show_voter_homepage_view(user.username)

def login_form_view() -> Response:
    return Response(status=200, body=_login_page())


def show_voter_homepage_view(username: str) -> Response:
    body = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        "<title>Home</title></head>"
        f"<body><h1>Welcome, {html.escape(username)}</h1></body></html>"
    ).encode("utf-8")
    return Response(status=200, body=body)

def credentials_incorrect_view(username: str) -> Response:
    return Response(status=200, body=_login_page("Incorrect username or password.", username))


def account_lockout_view() -> Response:
    return Response(status=200, body=_login_page(
        "This account is locked after too many failed attempts. Please try again later."
    ))


def _login_page(message: str = "", username: str = "") -> bytes:
    page = Template(_LOGIN_FORM.read_text(encoding="utf-8"))
    return page.safe_substitute(
        message=html.escape(message),
        username=html.escape(username, quote=True),
    ).encode("utf-8")