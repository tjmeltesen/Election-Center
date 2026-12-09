"""Typed JSON page state for the browser-rendered UI."""

from dataclasses import dataclass, field
from http import HTTPStatus

from controllers.base.response import Response
from models.geographic import GeographyInput


from controllers.base.presentation import view_response

LEVEL_PLURALS = {
    "state": "states",
    "county": "counties",
    "city": "cities",
    "constituency": "constituencies",
    "precinct": "precincts",
}


@dataclass
class GeographyFormView:
    role: str
    level: str
    csrf_token: str
    data: GeographyInput = field(default_factory=GeographyInput)
    errors: dict[str, str] = field(default_factory=dict)
    unit_id: int | None = None
    parent_choices: list[tuple[int, str]] = field(default_factory=list)
    mapping_choices: list[tuple[int, str]] = field(default_factory=list)
    dependency_note: str = ""

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        return view_response(self, status)


@dataclass
class GeographyResultView:
    role: str
    level: str
    name: str
    outcome: str = "added"
    parent_id: str = ""

    def render(self, status: HTTPStatus | None = None) -> Response:
        return view_response(self, status)
