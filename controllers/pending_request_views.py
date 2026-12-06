"""Typed JSON page state for the browser-rendered UI."""

from dataclasses import dataclass, field
from http import HTTPStatus

from controllers.base.response import Response
from models.reviews.pending_requests import (
    PendingFilters,
    PendingRequestPage,
)


from controllers.base.presentation import view_response


@dataclass
class PendingRequestView:
    filters: PendingFilters
    reviewer_role: str
    result: PendingRequestPage | None = None
    errors: dict[str, str] = field(default_factory=dict)
    message: str = ""
    retry_url: str = ""

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        return view_response(self, status)
