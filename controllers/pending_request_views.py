"""Pending-request page state and escaped template values."""

from dataclasses import asdict, dataclass, field
from datetime import timezone
from html import escape
from http import HTTPStatus

from controllers.base.rendering import render_page, template
from controllers.base.response import Response
from controllers.base.navigation import account_navigation
from controllers.base.view_helpers import navigation_link, select_options
from models.pending_requests import (
    APPLICATION_TIMEZONE,
    PendingFilters,
    PendingRequestPage,
)
from services.security.submissionValidation import ALLOWED_ROLES


@dataclass
class PendingRequestView:
    filters: PendingFilters
    reviewer_role: str
    result: PendingRequestPage | None = None
    errors: dict[str, str] = field(default_factory=dict)
    message: str = ""
    retry_url: str = ""

    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        values = {key: escape(value) for key, value in asdict(self.filters).items()}
        return render_page(
            "pending_requests.html",
            navigation=account_navigation("requests", self.reviewer_role),
            status=status,
            **values,
            **{
                f"{name}_error": escape(self.errors.get(name, ""))
                for name in ("start_date", "end_date", "zip_code", "role", "page")
            },
            role_options=self._role_options(),
            message=escape(self.message or self._result_message()),
            requests=self._rows(),
            pagination=self._pagination(),
            clear_filters=(
                navigation_link("clear-filters", "Clear filters", "/requests/pending")
                if self.filters.is_filtered
                else ""
            ),
            retry=navigation_link("retry-requests", "Retry", self.retry_url),
        )

    def _role_options(self) -> str:
        roles = ALLOWED_ROLES if self.reviewer_role == "Administrator" else {"Voter"}
        return select_options(
            roles,
            self.filters.role,
            "All available roles",
            preserve_selected=True,
        )

    def _result_message(self) -> str:
        if self.result is None:
            return ""
        if self.result.total:
            return (
                f"Showing {self.result.first}-{self.result.last} of {self.result.total}"
            )
        if self.result.queue_total == 0:
            return "No pending requests"
        return "No pending requests match these filters"

    def _rows(self) -> str:
        if self.result is None:
            return ""
        row = template("pending_requests/row.html")
        return "".join(
            row.substitute(
                request_id=request.request_id,
                name=(
                    template("pending_requests/review_link.html").substitute(
                        request_id=request.request_id, name=escape(request.name)
                    )
                    if request.role_name == "Voter"
                    else escape(request.name)
                ),
                submitted_at=escape(
                    request.submitted_at.replace(tzinfo=timezone.utc)
                    .astimezone(APPLICATION_TIMEZONE)
                    .strftime("%Y-%m-%d %H:%M:%S %Z")
                ),
                zip_code=escape(request.zip_code or "Not provided"),
                role_name=escape(request.role_name),
            )
            for request in self.result.requests
        )

    def _pagination(self) -> str:
        result = self.result
        if result is None or not result.total:
            return ""
        return template("pending_requests/pagination.html").substitute(
            page=result.page,
            pages=result.pages,
            previous=(
                navigation_link(
                    "previous-page", "Previous", self.filters.url(page=result.page - 1)
                )
                if result.page > 1
                else ""
            ),
            next=(
                navigation_link(
                    "next-page", "Next", self.filters.url(page=result.page + 1)
                )
                if result.page < result.pages
                else ""
            ),
        )
