from collections.abc import Callable
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from typing import Any
import json

from controllers.base.response import Response
from controllers.account_changes import (
    precinct_submission,
    role_submission,
    status_submission,
)
from controllers.account_creation import (
    creation_form,
    create_account_submission,
    resend_submission,
)
from controllers.election_release import race_release_form, release_race
from controllers.election_results import election_results
from controllers.password_setup import password_setup_form, password_setup_submission
from controllers.base.rendering import (
    VIEWS_PAGES,
    page_response,
    not_found_controller,
    root_controller,
    page_document,
    help_controller,
    voting_guide_controller,
)
from controllers.ballots import (
    ballot_activate,
    ballot_creation_data,
    ballot_generate,
    ballot_json,
    ballot_list_data,
    ballot_page,
    ballot_preview_data,
)
from controllers.geography import geography_dashboard
from controllers.election import election_dashboard
from controllers.election_delete import (
    election_delete_form,
    election_delete_submission,
)
from controllers.election_edit import (
    candidate_edit_form,
    candidate_edit_submission,
    candidate_form,
    candidate_submission,
    election_edit_form,
    election_edit_submission,
    election_form,
    election_submission,
    race_edit_form,
    race_edit_submission,
    race_form,
    race_submission,
)
from controllers.precincts import (
    precinct_constituency_link,
    precinct_constituency_unlink,
    precinct_coverage_add,
    precinct_coverage_remove,
    precinct_create,
    precinct_list,
    precinct_manage,
    precinct_manager_assign,
    precinct_manager_unassign,
    precinct_new_form,
    precinct_profile_submit,
)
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
from controllers.voting import vote_ballot, vote_cast, vote_done, vote_home, vote_review
from controllers.user_management import user_account_details, user_accounts
from controllers.voter_search import SEARCH_QUERY, voter_profile, voter_search
from controllers.profile_review import review_request, review_document, submit_decision
from controllers.account_update import account_settings_form, update_account_submission
from models.geographic import GEOGRAPHY_ROLES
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
UI_ASSETS = {
    "app.js",
    "operations.js",
    "people.js",
    "ballots.js",
    "voter.js",
    "styles.css",
    "header.css",
    "landing.css",
    "connected.css",
}

GET_ROUTES: dict[str, Callable[..., Response | bytes]] = {
    "/help": help_controller,
    "/voting-guide": voting_guide_controller,
    "/results": election_results,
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
    "/requests/review": review_request,
    "/requests/document": review_document,
    "/geography": geography_dashboard,
    "/geography/new": geography_form,
    "/geography/edit": geography_edit_form,
    "/geography/delete": geography_delete_form,
    "/elections": election_dashboard,
    "/elections/new": election_form,
    "/elections/edit": election_edit_form,
    "/elections/races/new": race_form,
    "/elections/races/edit": race_edit_form,
    "/elections/races/release": race_release_form,
    "/elections/candidates/new": candidate_form,
    "/elections/candidates/edit": candidate_edit_form,
    "/elections/delete": election_delete_form,
    "/account_settings": account_settings_form,
    "/ballots": ballot_page,
    "/ballots/data": ballot_list_data,
    "/ballots/new": ballot_page,
    "/ballots/new/data": ballot_creation_data,
    "/ballots/preview": ballot_page,
    "/ballots/preview/data": ballot_preview_data,
    "/voters": voter_search,
    "/voters/profile": voter_profile,
    "/precincts": precinct_list,
    "/precincts/new": precinct_new_form,
    "/precincts/manage": precinct_manage,
    "/vote": vote_home,
    "/vote/ballot": vote_ballot,
    "/vote/done": vote_done,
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
    "/users/account/precinct": precinct_submission,
    "/password-setup": password_setup_submission,
    "/ballots/generate": ballot_generate,
    "/ballots/activate": ballot_activate,
    "/geography/new": geography_submission,
    "/geography/edit": geography_edit_submission,
    "/geography/delete": geography_delete_submission,
    "/elections/new": election_submission,
    "/elections/edit": election_edit_submission,
    "/elections/races/new": race_submission,
    "/elections/races/edit": race_edit_submission,
    "/elections/races/release": release_race,
    "/elections/candidates/new": candidate_submission,
    "/elections/candidates/edit": candidate_edit_submission,
    "/elections/delete": election_delete_submission,
    "/logout": logout,
    "/users/update": update_account_submission,
    "/precincts/new": precinct_create,
    "/precincts/profile": precinct_profile_submit,
    "/precincts/coverage/add": precinct_coverage_add,
    "/precincts/coverage/remove": precinct_coverage_remove,
    "/precincts/constituency/link": precinct_constituency_link,
    "/precincts/constituency/unlink": precinct_constituency_unlink,
    "/precincts/manager/assign": precinct_manager_assign,
    "/precincts/manager/unassign": precinct_manager_unassign,
    "/vote/review": vote_review,
    "/vote/cast": vote_cast,
}

# Every route must declare public, password-setup, or role-restricted access.
PUBLIC_ROUTES = {
    "/help",
    "/voting-guide",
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

# form fields where every submitted value is kept, like a checkbox group
MULTI_VALUE_FIELDS = {"precinct_ids"}

ROUTE_PERMISSIONS: dict[str, set[str]] = {
    "/home": ALLOWED_ROLES,
    "/account_settings": ALLOWED_ROLES,
    "/results": ALLOWED_ROLES,
    "/users/update": ALLOWED_ROLES,
    "/requests/review": {"Administrator", "Poll Manager"},
    "/requests/document": {"Administrator", "Poll Manager"},
    "/requests/decision": {"Administrator", "Poll Manager"},
    "/ballots": {"Administrator", "Poll Manager"},
    "/ballots/data": {"Administrator", "Poll Manager"},
    "/ballots/new": {"Administrator"},
    "/ballots/new/data": {"Administrator"},
    "/ballots/preview": {"Administrator", "Poll Manager"},
    "/ballots/preview/data": {"Administrator", "Poll Manager"},
    "/ballots/generate": {"Administrator"},
    "/ballots/activate": {"Administrator", "Poll Manager"},
    "/geography": GEOGRAPHY_ROLES,
    "/geography/new": GEOGRAPHY_ROLES,
    "/geography/edit": GEOGRAPHY_ROLES,
    "/geography/delete": GEOGRAPHY_ROLES,
    "/elections": {"Administrator", "Poll Manager"},
    "/elections/new": {"Administrator"},
    "/elections/edit": {"Administrator"},
    "/elections/races/new": {"Administrator"},
    "/elections/races/edit": {"Administrator"},
    "/elections/races/release": {"Administrator", "Poll Manager"},
    "/elections/candidates/new": {"Administrator"},
    "/elections/candidates/edit": {"Administrator"},
    "/elections/delete": {"Administrator"},
    "/users": {"Administrator", "Poll Manager"},
    "/users/account": {"Administrator", "Poll Manager"},
    "/users/create": {"Administrator", "Poll Manager"},
    "/users/account/resend": {"Administrator", "Poll Manager"},
    "/users/account/role": {"Administrator", "Poll Manager"},
    "/users/account/status": {"Administrator", "Poll Manager"},
    "/users/account/precinct": {"Administrator"},
    "/voters": {"Administrator", "Poll Manager"},
    "/voters/profile": {"Administrator", "Poll Manager"},
    # S3 UC01: precinct management is Administrator-only (UC01-FR01).
    "/precincts": {"Administrator"},
    "/precincts/new": {"Administrator"},
    "/precincts/manage": {"Administrator"},
    "/precincts/profile": {"Administrator"},
    "/precincts/coverage/add": {"Administrator"},
    "/precincts/coverage/remove": {"Administrator"},
    "/precincts/constituency/link": {"Administrator"},
    "/precincts/constituency/unlink": {"Administrator"},
    "/precincts/manager/assign": {"Administrator"},
    "/precincts/manager/unassign": {"Administrator"},
    # S3 UC05: only Voters cast ballots.
    "/vote": {"Voter"},
    "/vote/ballot": {"Voter"},
    "/vote/review": {"Voter"},
    "/vote/cast": {"Voter"},
    "/vote/done": {"Voter"},
}

# GET query input is opt-in and separate from trusted session/cookie context.
CONTROLLER_QUERY: dict[Callable[..., object], tuple[str, ...]] = {
    account_settings_form: ("edit",),
    review_request: ("request_id",),
    review_document: ("request_id", "evidence_id"),
    user_accounts: (
        "q",
        "role",
        "status",
        "start_date",
        "end_date",
        "zip_code",
        "page",
        "notice",
    ),
    user_account_details: (
        "user_id",
        "q",
        "role",
        "status",
        "start_date",
        "end_date",
        "zip_code",
        "page",
    ),
    geography_dashboard: ("level", "state_id", "county_id", "city_id"),
    geography_form: ("level", "parent_id"),
    geography_edit_form: ("level", "unit_id"),
    geography_delete_form: ("level", "unit_id"),  # the delete page reads these too
    election_dashboard: (
        "tab",
        "status",
        "date",
        "q",
        "election_id",
        "office",
        "race_id",
    ),
    election_edit_form: ("election_id",),
    race_form: ("election_id",),
    race_edit_form: ("race_id",),
    race_release_form: ("race_id",),
    candidate_form: ("race_id",),
    candidate_edit_form: ("candidate_id",),
    election_delete_form: ("kind", "record_id"),
    ballot_page: ("election_name", "precinct_search", "election_id", "precinct_id"),
    ballot_list_data: (
        "election_name",
        "precinct_search",
        "election_id",
        "precinct_id",
    ),
    ballot_preview_data: ("election_id", "precinct_id"),
    voter_search: SEARCH_QUERY,
    voter_profile: ("user_id", *SEARCH_QUERY),
    precinct_list: ("notice",),
    precinct_manage: ("precinct_id", "notice"),
    vote_ballot: ("election_id",),
    election_results: ("election_id",),
}

# Trusted cookie args; most authenticated controllers only need session_token.
_SESSION_CONTEXT = frozenset(
    {
        home,
        root_controller,
        review_request,
        review_document,
        submit_decision,
        geography_dashboard,
        geography_form,
        geography_submission,
        geography_edit_form,
        geography_edit_submission,
        geography_delete_form,
        geography_delete_submission,
        election_dashboard,
        election_form,
        election_submission,
        election_edit_form,
        election_edit_submission,
        race_form,
        race_submission,
        race_edit_form,
        race_edit_submission,
        race_release_form,
        release_race,
        candidate_form,
        candidate_submission,
        candidate_edit_form,
        candidate_edit_submission,
        election_delete_form,
        election_delete_submission,
        user_account_details,
        user_accounts,
        creation_form,
        create_account_submission,
        resend_submission,
        role_submission,
        status_submission,
        precinct_submission,
        ballot_page,
        ballot_list_data,
        ballot_creation_data,
        ballot_preview_data,
        ballot_generate,
        ballot_activate,
        voter_search,
        voter_profile,
        account_settings_form,
        update_account_submission,
        precinct_list,
        precinct_new_form,
        precinct_create,
        precinct_manage,
        precinct_profile_submit,
        precinct_coverage_add,
        precinct_coverage_remove,
        precinct_constituency_link,
        precinct_constituency_unlink,
        precinct_manager_assign,
        precinct_manager_unassign,
        vote_home,
        vote_ballot,
        vote_review,
        vote_cast,
        vote_done,
        election_results,
    }
)
_CONTROLLER_CONTEXT_SPECIAL: dict[Callable[..., object], tuple[str, ...]] = {
    logout: ("session_token", "password_setup_token"),
    password_setup_form: ("password_setup_token",),
    password_setup_submission: ("password_setup_token",),
    one_time_code_validation: ("recovery_token",),
    new_password_submission: ("recovery_token",),
}

_BALLOT_MUTATIONS = {
    "/ballots/generate",
    "/ballots/activate",
}


class ElectionServerHandler(BaseHTTPRequestHandler):
    _account_name: str | None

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
        names = _CONTROLLER_CONTEXT_SPECIAL.get(controller)
        if names is None:
            names = ("session_token",) if controller in _SESSION_CONTEXT else ()
        return {name: self._extract_session_token(name) for name in names}

    def _ballot_wants_json(self, path: str) -> bool:
        return (path.startswith("/ballots/") and path.endswith("/data")) or (
            self.command == "POST" and path in _BALLOT_MUTATIONS
        )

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
            self._account_name = session_data.get("name") if session_data else None
            return True
        if self._ballot_wants_json(path):
            status = permission_error.status
            message = (
                "Authentication required."
                if status == HTTPStatus.UNAUTHORIZED
                else "Access denied."
            )
            self.send_controller_response(ballot_json({"error": message}, status))
            return False
        permission_error.headers = {
            **(permission_error.headers or {}),
            "Cache-Control": "no-store",
        }
        self.send_controller_response(permission_error)
        return False

    def send_not_found(self, reason: str = "Resource not found") -> None:
        logger.error("%d: %s", HTTPStatus.NOT_FOUND, reason, exc_info=False)
        self.send_controller_response(
            page_response(
                "message",
                {"title": "404 Not Found", "message": "This page could not be found."},
                status=HTTPStatus.NOT_FOUND,
            )
        )

    def _serve_ui_asset(self, path: str) -> None:
        name = path.removeprefix("/ui/")
        if name not in UI_ASSETS:
            self.send_not_found("UI asset not found")
            return
        self.send_controller_response(
            Response(
                body=(VIEWS_PAGES / name).read_bytes(),
                headers={
                    "Content-Type": STATIC_CONTENT_TYPES[Path(name).suffix],
                    "Cache-Control": "no-cache",
                },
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
        self._account_name = None
        path = ""
        try:
            url = urlsplit(self.path)
            path = url.path
            if path.startswith("/ui/"):
                self._serve_ui_asset(path)
                return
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
            if self._ballot_wants_json(path):
                self.send_controller_response(ballot_json({"error": message}, status))
            elif path == "/register":
                if status == HTTPStatus.SERVICE_UNAVAILABLE:
                    message = "Registration failed. Please try again later."
                self.send_controller_response(register_form(message, status))
            else:
                self.send_controller_response(
                    page_response(
                        "message",
                        {"title": status.phrase, "message": message},
                        status=status,
                    )
                )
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
        if path.startswith("/elections/"):
            limit = 64 * 1024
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
        if path in {"/vote/review", "/vote/cast"} and any(
            len(values) > 1 for values in parsed.values()
        ):
            self._submission_error(path, "Select at most one candidate in each race.")
            return None
        if (
            path == "/users/account/status"
            and len(parsed.get("account_status", [])) > 1
        ):
            self._submission_error(path, "Select exactly one supported status.")
            return None
        return normalize_submission(
            {
                key: tuple(values) if key in MULTI_VALUE_FIELDS else values[0]
                for key, values in parsed.items()
            }
        )

    def do_POST(self) -> None:
        self._response_started = False
        self._account_name = None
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

        response_headers = {
            name.lower(): value for name, value in (response.headers or {}).items()
        }
        if response_headers.get("content-type", "").startswith("application/json"):
            payload = json.loads(body)
            if "screen" in payload and "application/json" not in self.headers.get(
                "Accept", ""
            ):
                data = payload["data"]
                if self._account_name and (
                    data.get("role") or data.get("reviewer_role")
                ):
                    data["account_name"] = self._account_name
                body = page_document(payload, self.path)
                response_headers["content-type"] = "text/html; charset=utf-8"

        # Header names are case-insensitive; derive framing from the actual body.
        headers = {"content-type": "text/html; charset=utf-8"}
        headers.update(response_headers)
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
