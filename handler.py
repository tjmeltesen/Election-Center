from collections.abc import Callable
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from typing import Any

from controllers.base.response import Response
from controllers.account_changes import role_submission, status_submission
from controllers.account_creation import (
    creation_form,
    create_account_submission,
    resend_submission,
)
from controllers.password_setup import password_setup_form, password_setup_submission
from controllers.controllers import (
    not_found_controller,
    root_controller,
)
from controllers.geography import geography_dashboard
from controllers.geography_delete import (
    geography_delete_form,
    geography_delete_submission,
)
from controllers.geography_edit import (
    geography_edit_form,
    geography_edit_submission,
    geography_form,
    geography_submission,
)
from controllers.login import home, login, login_form_view, logout
from controllers.recovery import (
    code_controller,
    new_password_controller,
    new_password_submission,
    one_time_code_validation,
    recovery_controller,
    submit_recovery,
)
from controllers.register import register, register_form
from controllers.user_management import user_account_details, user_accounts
from controllers.voter_search import SEARCH_QUERY, voter_profile, voter_search
from controllers.pending_requests import pending_requests
from controllers.profile_review import review_request, review_document, submit_decision
from controllers.account_update import account_settings_form, update_account_submission
from services.logger import get_logger
from services.security.rbac import check_permission
from services.security.submissionValidation import ALLOWED_ROLES, normalize_submission
from services.security.multipart import MAX_MULTIPART_BYTES, parse_multipart

logger = get_logger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_CONTENT_TYPES: dict[str, str] = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
}

GET_ROUTES: dict[str, Callable[..., Response | bytes]] = {
    "/home": home,
    "/": root_controller,
    "/recovery.html": recovery_controller,
    "/login_form.html": login_form_view,
    "/register_form.html": register_form,
    "/code_confirmation.html": code_controller,
    "/new_password.html": new_password_controller,
    "/404.html": not_found_controller,
    "/logout": logout,
    "/users": user_accounts,
    "/users/account": user_account_details,
    "/users/create": creation_form,
    "/password-setup": password_setup_form,
    "/requests/pending": pending_requests,
    "/requests/review": review_request,
    "/requests/document": review_document,
    "/geography": geography_dashboard,
    "/geography/new": geography_form,
    "/geography/edit": geography_edit_form,
    "/geography/delete": geography_delete_form,
    "/account_settings": account_settings_form,
    "/voters": voter_search,
    "/voters/profile": voter_profile,
}

POST_ROUTES: dict[str, Callable[..., Response]] = {
    "/requests/decision": submit_decision,
    "/password-recovery": submit_recovery,
    "/register": register,
    "/code-confirmation": one_time_code_validation,
    "/new-password": new_password_submission,
    "/login": login,
    "/users/create": create_account_submission,
    "/users/account/resend": resend_submission,
    "/users/account/role": role_submission,
    "/users/account/status": status_submission,
    "/password-setup": password_setup_submission,
    "/geography/new": geography_submission,
    "/geography/edit": geography_edit_submission,
    "/geography/delete": geography_delete_submission,
    "/logout": logout,
    "/users/update": update_account_submission,
}

# Every route must declare public, password-setup, or role-restricted access.
PUBLIC_ROUTES = {
    "/",
    "/recovery.html",
    "/login_form.html",
    "/register_form.html",
    "/code_confirmation.html",
    "/new_password.html",
    "/404.html",
    "/logout",
    "/password-recovery",
    "/register",
    "/code-confirmation",
    "/new-password",
    "/login",
}
PASSWORD_SETUP_ROUTES = {"/password-setup"}

ROUTE_PERMISSIONS: dict[str, set[str]] = {
    "/home": ALLOWED_ROLES,
    "/account_settings": ALLOWED_ROLES,
    "/users/update": ALLOWED_ROLES,
    "/requests/review": {"Administrator", "Poll Manager"},
    "/requests/document": {"Administrator", "Poll Manager"},
    "/requests/decision": {"Administrator", "Poll Manager"},
    "/requests/pending": {"Administrator", "Poll Manager"},
    "/geography": {"Administrator", "Poll Manager"},
    "/geography/new": {"Administrator", "Poll Manager"},
    "/geography/edit": {"Administrator", "Poll Manager"},
    "/geography/delete": {"Administrator", "Poll Manager"},
    "/users": {"Administrator"},
    "/users/account": {"Administrator"},
    "/users/create": {"Administrator"},
    "/users/account/resend": {"Administrator"},
    "/users/account/role": {"Administrator"},
    "/users/account/status": {"Administrator"},
    "/voters": {"Administrator", "Poll Manager"},
    "/voters/profile": {"Administrator", "Poll Manager"},
}

# GET query input is opt-in and separate from trusted session/cookie context.
CONTROLLER_QUERY: dict[Callable[..., object], tuple[str, ...]] = {
    review_request: ("request_id",),
    review_document: ("request_id", "evidence_id"),
    pending_requests: ("q", "start_date", "end_date", "zip_code", "role", "page"),
    user_accounts: ("q", "role", "status", "page"),
    user_account_details: ("user_id", "q", "role", "status", "page"),
    geography_dashboard: ("level", "state_id", "county_id", "city_id"),
    geography_form: ("level", "parent_id"),
    geography_edit_form: ("level", "unit_id"),
    geography_delete_form: ("level", "unit_id"),  # the delete page reads these too
    voter_search: SEARCH_QUERY,
    voter_profile: ("user_id", *SEARCH_QUERY),
}

# Trusted arguments required by each controller, independent of its route URL.
CONTROLLER_CONTEXT: dict[Callable[..., object], tuple[str, ...]] = {
    home: ("session_token",),
    review_request: ("session_token",),
    review_document: ("session_token",),
    submit_decision: ("session_token",),
    pending_requests: ("session_token",),
    geography_dashboard: ("session_token",),
    geography_form: ("session_token",),
    geography_submission: ("session_token",),
    geography_edit_form: ("session_token",),
    geography_edit_submission: ("session_token",),
    geography_delete_form: ("session_token",),
    geography_delete_submission: ("session_token",),
    logout: ("session_token", "password_setup_token"),
    user_account_details: ("session_token",),
    creation_form: ("session_token",),
    create_account_submission: ("session_token",),
    resend_submission: ("session_token",),
    role_submission: ("session_token",),
    status_submission: ("session_token",),
    voter_search: ("session_token",),
    voter_profile: ("session_token",),
    password_setup_form: ("password_setup_token",),
    password_setup_submission: ("password_setup_token",),
    one_time_code_validation: ("recovery_token",),
    new_password_submission: ("recovery_token",),
    account_settings_form: ("session_token",),
    update_account_submission: ("session_token",),
}


class ElectionServerHandler(BaseHTTPRequestHandler):
    def _extract_session_token(self, name: str = "session_token") -> str | None:
        try:
            cookie = SimpleCookie()
            cookie.load(self.headers.get("Cookie", ""))
            return cookie[name].value if name in cookie else None
        except CookieError:
            return None

    def _resolve_session(
        self, *, setup_required: bool = False
    ) -> dict[str, Any] | None:
        token = self._extract_session_token(
            "password_setup_token" if setup_required else "session_token"
        )
        if not token:
            return None
        from services.security import session as session_service

        lookup = (
            session_service.get_setup_session
            if setup_required
            else session_service.get_session
        )
        return lookup(token)

    def _controller_context(
        self, controller: Callable[..., object]
    ) -> dict[str, str | None]:
        """Supply trusted cookies for the controller's declared arguments."""
        return {
            name: self._extract_session_token(name)
            for name in CONTROLLER_CONTEXT.get(controller, ())
        }

    def _authorize_route(self, path: str) -> bool:
        """Apply the same role checks and response headers for GET and POST."""
        if path in PUBLIC_ROUTES:
            return True
        setup_required = path in PASSWORD_SETUP_ROUTES
        session_data = self._resolve_session(setup_required=setup_required)
        user_role = session_data.get("role_name") if session_data else None
        required_roles = (
            ALLOWED_ROLES if setup_required else ROUTE_PERMISSIONS.get(path, set())
        )
        permission_error = check_permission(user_role, required_roles)
        if permission_error is None:
            return True
        permission_error.headers = {
            **(permission_error.headers or {}),
            "Cache-Control": "no-store",
        }
        self.send_controller_response(permission_error)
        return False

    def send_not_found(self, reason: str = "Resource not found") -> None:
        logger.error("%d: %s", HTTPStatus.NOT_FOUND, reason, exc_info=False)
        content_type = "text/html; charset=utf-8"
        try:
            body = not_found_controller()
        except OSError:
            logger.exception("404 template unavailable")
            body = b"404 Not Found"
            content_type = "text/plain; charset=utf-8"
        self.send_controller_response(
            Response(
                status=HTTPStatus.NOT_FOUND,
                body=body,
                headers={"Content-Type": content_type},
            )
        )

    def _serve_static_file(self, path: str) -> None:
        """Serve safe public static files with strict path traversal isolation."""
        relative = path.removeprefix("/static/").lstrip("/")
        file_path = (STATIC_DIR / relative).resolve()
        if not file_path.is_relative_to(STATIC_DIR) or not file_path.is_file():
            self.send_not_found(f"Static file not found: {path}")
            return
        content_type = STATIC_CONTENT_TYPES.get(
            file_path.suffix.lower(), "application/octet-stream"
        )
        try:
            content = file_path.read_bytes()
        except OSError:
            logger.exception("Static file read failed: path=%s", path)
            self.send_not_found("Static asset unavailable")
            return
        self.send_controller_response(
            Response(
                body=content,
                headers={
                    "Content-Type": content_type,
                    "Cache-Control": "public, max-age=3600",
                },
            )
        )

    def do_GET(self) -> None:
        self._response_started = False
        path = ""
        try:
            url = urlsplit(self.path)
            path = url.path
            if path.startswith("/static/"):
                self._serve_static_file(path)
                return

            controller = GET_ROUTES.get(path)
            if controller is None:
                self.send_not_found(f"Route not found: {path}")
                return

            if not self._authorize_route(path):
                return

            parsed = parse_qs(url.query, keep_blank_values=True)
            query: dict[str, str | None] = {
                name: parsed[name][0]
                for name in CONTROLLER_QUERY.get(controller, ())
                if name in parsed
            }
            # Query input never supplies or overwrites trusted arguments.
            query.update(self._controller_context(controller))
            result = controller(**query)

            self.send_controller_response(
                result if isinstance(result, Response) else Response(body=result)
            )
        except Exception:
            logger.exception("Unhandled request failure: method=GET path=%s", path)
            if self._response_started:
                self.close_connection = True
                return
            self._submission_error(
                path, "Request temporarily unavailable.", HTTPStatus.SERVICE_UNAVAILABLE
            )

    def _submission_error(
        self, path: str, message: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST
    ) -> None:
        """Send form errors and contain failures while sending a generic 503."""
        try:
            if path == "/register":
                if status == HTTPStatus.SERVICE_UNAVAILABLE:
                    message = "Registration failed. Please try again later."
                self.send_controller_response(register_form(message, status))
            else:
                # send_error writes its own headers; do not send a second response.
                self._response_started = True
                self.send_error(status, message)
        except Exception:
            if status != HTTPStatus.SERVICE_UNAVAILABLE:
                raise
            logger.exception("Failure response could not be sent: path=%s", path)
            self.close_connection = True

    def _read_submission(self, path: str) -> dict[str, Any] | None:
        """Read bounded form input and handle expected request-format errors."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._submission_error(
                path, "Registration failed. Invalid form submission."
            )
            return None

        content_type = self.headers.get(
            "Content-Type", "application/x-www-form-urlencoded"
        )
        multipart = path == "/register" and content_type.lower().startswith(
            "multipart/form-data"
        )
        limit = MAX_MULTIPART_BYTES if multipart else 4096
        if length < 0:
            self._submission_error(path, "Invalid form submission.")
            return None
        if length > limit:
            self._submission_error(
                path,
                (
                    "Registration failed. The upload is too large. Each document must be at most 5 MB."
                    if multipart
                    else "Form submission is too large."
                ),
            )
            return None

        body = self.rfile.read(length)
        if len(body) != length:
            self._submission_error(path, "Incomplete form submission.")
            return None
        try:
            if multipart:
                return parse_multipart(content_type, body)
            parsed = parse_qs(body.decode("utf-8"), keep_blank_values=True)
        except (UnicodeError, ValueError):
            self._submission_error(
                path,
                (
                    "Invalid document upload. Supply exactly two PDF, JPEG or PNG documents, up to 5 MB each."
                    if multipart
                    else "Invalid form submission."
                ),
            )
            return None
        if (
            path in {"/users/create", "/users/account/role"}
            and len(parsed.get("role_name", [])) > 1
        ):
            self.send_controller_response(
                Response(
                    status=HTTPStatus.BAD_REQUEST,
                    body=b"Select exactly one supported role.",
                    headers={
                        "Content-Type": "text/plain; charset=utf-8",
                        "Cache-Control": "no-store",
                    },
                )
            )
            return None
        if (
            path == "/users/account/status"
            and len(parsed.get("account_status", [])) > 1
        ):
            self._submission_error(path, "Select exactly one supported status.")
            return None
        return normalize_submission({key: values[0] for key, values in parsed.items()})

    def do_POST(self) -> None:
        self._response_started = False
        path = ""
        try:
            path = urlsplit(self.path).path
            controller = POST_ROUTES.get(path)
            if controller is None:
                self.send_not_found(f"Route not found: {path}")
                return

            if not self._authorize_route(path):
                return

            form = self._read_submission(path)
            if form is None:
                return

            # Trusted context always overwrites submitted values, including missing cookies.
            form.update(self._controller_context(controller))

            self.send_controller_response(controller(**form))
        except Exception:
            logger.exception("Unhandled request failure: method=POST path=%s", path)
            if self._response_started:
                self.close_connection = True
                return
            self._submission_error(
                path, "Request temporarily unavailable.", HTTPStatus.SERVICE_UNAVAILABLE
            )

    def send_controller_response(self, response: Response) -> None:
        if response.message:
            log_response = (
                logger.error
                if response.status >= HTTPStatus.BAD_REQUEST
                else logger.info
            )
            log_response("%d: %s", response.status, response.message, exc_info=False)

        body = response.body or b""
        if isinstance(body, str):
            body = body.encode("utf-8")

        # Header names are case-insensitive; derive framing from the actual body.
        headers = {"content-type": "text/html; charset=utf-8"}
        headers.update(
            {name.lower(): value for name, value in (response.headers or {}).items()}
        )
        headers["content-length"] = str(len(body))
        if response.location is not None:
            headers["location"] = response.location

        self.send_response(response.status)
        for name, value in headers.items():
            self.send_header(name.title(), value)
        for cookie in response.cookies:
            self.send_header("Set-Cookie", cookie)

        self._response_started = True
        self.end_headers()
        if body:
            self.wfile.write(body)
