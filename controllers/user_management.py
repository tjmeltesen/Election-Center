"""Account management requests; dataclass views supply the page state."""

from http import HTTPStatus

from controllers.base.response import Response
from controllers.base.view_helpers import session_role
from controllers.user_management_views import (
    AccountDetailView,
    AccountListView,
    AccountPage,
    SearchQuery,
)
from models.dbservice import DBService
from models.reviews.pending_requests import (
    PendingFilters,
    account_extras,
    management_conditions,
    validate_filters,
)
from models.users.account import Account
from services.internal import precinctService
from services.logger import get_logger
from services.security.hashing import generate_csrf_token
from services.security.rbac import check_permission

logger = get_logger(__name__)
VIEWER_ROLES = {"Administrator", "Poll Manager"}


def user_accounts(
    *,
    q: str = "",
    role: str = "",
    status: str = "",
    start_date: str = "",
    end_date: str = "",
    zip_code: str = "",
    page: str = "1",
    notice: str = "",
    session_token: str | None = None,
    message: str = "",
    response_status: HTTPStatus = HTTPStatus.OK,
) -> Response:
    viewer_role = session_role(session_token)
    denial = check_permission(viewer_role or None, VIEWER_ROLES)
    if denial is not None:
        return denial
    query = SearchQuery(q, role, status, start_date, end_date, zip_code)
    view = AccountListView(
        query, message=message, notice=notice, viewer_role=viewer_role
    )
    filters = PendingFilters("", start_date, end_date, zip_code, role)
    view.errors = validate_filters(filters)
    try:
        page_number = int(page)
        if page_number < 1:
            raise ValueError("Page must be positive")
    except ValueError:
        logger.warning(
            "Account list rejected: status=400 field=page reason=expected_integer"
        )
        view.message = "Invalid page. Clear the search and filters and try again."
        return view.render(HTTPStatus.BAD_REQUEST)
    if view.errors:
        logger.warning(
            "Account list rejected: status=400 field_errors=%s", list(view.errors)
        )
        view.message = "Correct the highlighted filters and try again."
        return view.render(HTTPStatus.BAD_REQUEST)
    try:
        with DBService.transaction():
            conditions = management_conditions(filters)
            total = Account.count_for_management(
                q=query.q, role=query.role, status=query.status, conditions=conditions
            )
            result = AccountPage(total=total)
            result.page = min(page_number, result.pages)
            result.accounts = Account.list_for_management(
                q=query.q,
                role=query.role,
                status=query.status,
                page=result.page,
                conditions=conditions,
            )
            result.extras = account_extras(
                [int(account.user_id or 0) for account in result.accounts]
            )
            result.precincts = precinctService.precinct_choices()
            view.result = result
        if session_token is not None:
            view.role_csrf_token = generate_csrf_token(
                session_token, "/users/account/role"
            )
            view.status_csrf_token = generate_csrf_token(
                session_token, "/users/account/status"
            )
            if viewer_role == "Administrator":
                view.precinct_csrf_token = generate_csrf_token(
                    session_token, "/users/account/precinct"
                )
    except ValueError:
        logger.warning("Account list rejected: status=400 reason=invalid_filters")
        view.message = "Invalid search or filters. Clear them and try again."
        return view.render(HTTPStatus.BAD_REQUEST)
    except Exception:
        logger.exception("Account list lookup failed")
        view.message = "Unable to load accounts"
        view.retry_url = query.url("/users", page=page_number)
        return view.render(HTTPStatus.SERVICE_UNAVAILABLE)
    return view.render(response_status)


def user_account_details(
    *,
    user_id: str = "",
    q: str = "",
    role: str = "",
    status: str = "",
    start_date: str = "",
    end_date: str = "",
    zip_code: str = "",
    page: str = "1",
    session_token: str | None = None,
    message: str = "",
    response_status: HTTPStatus = HTTPStatus.OK,
) -> Response:
    query = SearchQuery(q, role, status, start_date, end_date, zip_code)
    view = AccountDetailView(
        back_url=query.url("/users", page=page),
        message=message,
        viewer_role=session_role(session_token),
    )
    try:
        identifier = int(user_id)
        if identifier < 1:
            raise ValueError("Account ID must be positive")
    except ValueError:
        logger.warning(
            "Account details rejected: status=400 field=user_id reason=expected_integer"
        )
        view.message = (
            "Invalid account ID. Return to the account list and select an account."
        )
        return view.render(HTTPStatus.BAD_REQUEST)
    try:
        view.account = Account.get_by_id(identifier)
        if session_token is not None and view.account is not None:
            view.role_csrf_token = generate_csrf_token(
                session_token, "/users/account/role"
            )
            view.status_csrf_token = generate_csrf_token(
                session_token, "/users/account/status"
            )
        if (
            session_token is not None
            and view.account is not None
            and view.account.account_status == "Approved"
            and view.account.must_change_password
        ):
            view.resend_user_id = identifier
            view.csrf_token = generate_csrf_token(
                session_token, "/users/account/resend"
            )
    except Exception:
        logger.exception("Account summary lookup failed")
        view.message = "Unable to load account"
        view.retry_url = query.url("/users/account", page=page, user_id=identifier)
        return view.render(HTTPStatus.SERVICE_UNAVAILABLE)
    if view.account is None:
        logger.warning("Account details rejected: status=404 reason=account_not_found")
        view.message = "Account no longer available"
        return view.render(HTTPStatus.NOT_FOUND)
    return view.render(response_status)
