"""Typed JSON page state for the browser-rendered UI."""

from dataclasses import dataclass, field
from http import HTTPStatus

from controllers.base.response import Response
from controllers.base.presentation import view_response
from models.elections import Election, ElectionInput
from models.elections.errors import RaceSetupInput
from services.timezones import CENTRAL_TIME_ZONE

TAB_NOUNS = {
    "elections": ("election", "elections"),
    "races": ("race", "races"),
    "candidates": ("candidate", "candidates"),
}


@dataclass
class ElectionDashboardView:
    role: str
    tab: str = "elections"
    message: str = ""
    title: str = "Election setup"
    elections: list[Election] = field(default_factory=list)
    election_precincts: dict[int, int] = field(default_factory=dict)
    statuses: tuple[str, ...] = ()
    status: str = ""
    polling_date: str = ""
    title_filter: str = ""

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        return view_response(self, status)


@dataclass
class ElectionFormView:
    role: str
    csrf_token: str
    data: ElectionInput = field(
        default_factory=lambda: ElectionInput(time_zone=CENTRAL_TIME_ZONE)
    )
    errors: dict[str, str] = field(default_factory=dict)
    election_id: int | None = None
    precinct_groups: dict[str, list[tuple[int, str]]] = field(default_factory=dict)
    constituency_choices: list[tuple[int, str]] = field(default_factory=list)
    races: list[RaceSetupInput] = field(default_factory=list)
    saved_races: list[RaceSetupInput] = field(default_factory=list)

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        return view_response(self, status)


@dataclass
class ElectionResultView:
    role: str
    tab: str
    name: str
    outcome: str = "added"

    def render(self, status: HTTPStatus | None = None) -> Response:
        return view_response(self, status)
