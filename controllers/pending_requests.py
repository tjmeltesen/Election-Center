"""Protected, read-only pending profile-request page."""

from http import HTTPStatus

from controllers.base.response import Response
from controllers.pending_request_views import PendingRequestView
from models.reviews.pending_requests import (
    PendingFilters,
    list_pending_requests,
    validate_filters,
)
from services.logger import get_logger
from services.security import session
from services.security.rbac import check_permission

logger = get_logger(__name__)
REVIEWER_ROLES = {"Administrator", "Poll Manager"}


def pending_requests(
    *,
    q: str = "",
    start_date: str = "",
    end_date: str = "",
    zip_code: str = "",
    role: str = "",
    page: str = "1",
    session_token: str | None = None,
) -> Response:
    """Recheck the live reviewer before validating or loading applicant data."""
    try:
        reviewer = session.get_session(session_token)
    except Exception:
        logger.exception("Pending reviewer lookup failed")
        reviewer = None
    reviewer_role = str(reviewer["role_name"]) if reviewer else None
    denial = check_permission(reviewer_role, REVIEWER_ROLES)
    if denial is not None:
        return denial
    assert reviewer_role is not None
    filters = PendingFilters(q, start_date, end_date, zip_code, role)
    if reviewer_role == "Poll Manager" and filters.role in REVIEWER_ROLES:
        denial = check_permission(reviewer_role, {"Administrator"})
        assert denial is not None
        return denial

    view = PendingRequestView(filters, reviewer_role)
    view.errors = validate_filters(filters)
    try:
        page_number = int(page)
        if page_number < 1:
            raise ValueError("Invalid page")
    except ValueError:
        page_number = 1
        view.errors["page"] = "Enter a positive page number."
    if view.errors:
        logger.warning(
            "Pending requests rejected: status=400 field_errors=%s", view.errors
        )
        view.message = "Correct the highlighted filters and try again."
        return view.render(HTTPStatus.BAD_REQUEST)
    try:
        view.result = list_pending_requests(filters, reviewer_role, page_number)
    except Exception:
        logger.exception("Pending request lookup failed")
        view.message = "Requests could not be loaded. Please try again."
        view.retry_url = filters.url(page=page_number)
        return view.render(HTTPStatus.SERVICE_UNAVAILABLE)
    return view.render()
