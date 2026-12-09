"""Typed JSON page state for the browser-rendered UI."""

from dataclasses import dataclass, field
from http import HTTPStatus

from controllers.base.response import Response
from models.geographic import City, Constituency, County, Precinct, State
from services.internal.precinctService import PrecinctRow


from controllers.base.presentation import view_response


@dataclass
class GeographyView:
    role: str
    level: str = "state"
    message: str = ""
    title: str = "Electoral geography"
    states: list[State] = field(default_factory=list)
    counties: list[County] = field(default_factory=list)
    cities: list[City] = field(default_factory=list)
    precincts: list[Precinct] = field(default_factory=list)
    constituencies: list[Constituency] = field(default_factory=list)
    state_choices: list[State] = field(default_factory=list)
    county_choices: list[County] = field(default_factory=list)
    city_choices: list[City] = field(default_factory=list)
    constituency_choices: list[Constituency] = field(default_factory=list)
    state_id: str = ""
    county_id: str = ""
    city_id: str = ""
    edit_csrf_token: str = ""
    assignment_counts: dict[str, dict[int, int]] = field(default_factory=dict)
    precinct_rows: list[PrecinctRow] = field(default_factory=list)
    unassigned: int | None = None

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        return view_response(self, status)
