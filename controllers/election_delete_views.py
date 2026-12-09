"""Typed JSON page state for the browser-rendered UI."""

from dataclasses import dataclass
from http import HTTPStatus

from controllers.base.response import Response


from controllers.base.presentation import view_response


@dataclass
class ElectionDeleteView:
    role: str
    kind: str
    record_id: int
    name: str
    csrf_token: str
    blocked: str = ""
    error: str = ""

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        return view_response(self, status)
