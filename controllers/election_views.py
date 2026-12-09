"""Typed JSON page state for the browser-rendered UI."""

from dataclasses import dataclass, field
from http import HTTPStatus

from controllers.base.response import Response
from models.elections import (
    Candidate,
    CandidateInput,
    Election,
    ElectionInput,
    Race,
    RaceInput,
)


from controllers.base.presentation import view_response
from services.timezones import CENTRAL_TIME_ZONE

ELECTION_TABS: dict[str, str] = {
    "elections": "Elections",
    "races": "Races",
    "candidates": "Candidates",
}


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
    races: list[Race] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)
    election_names: dict[int, str] = field(default_factory=dict)
    constituency_names: dict[int, str] = field(default_factory=dict)
    election_precincts: dict[int, int] = field(default_factory=dict)
    race_precincts: dict[int, int] = field(default_factory=dict)
    election_choices: list[tuple[int, str]] = field(default_factory=list)
    race_choices: list[tuple[int, str]] = field(default_factory=list)
    statuses: tuple[str, ...] = ()
    status: str = ""
    polling_date: str = ""
    title_filter: str = ""
    election_id: str = ""
    office: str = ""
    race_id: str = ""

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
    precinct_choices: list[tuple[int, str]] = field(default_factory=list)

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        return view_response(self, status)


@dataclass
class RaceFormView:
    role: str
    csrf_token: str
    data: RaceInput = field(default_factory=RaceInput)
    errors: dict[str, str] = field(default_factory=dict)
    race_id: int | None = None
    election_choices: list[tuple[int, str]] = field(default_factory=list)
    constituency_choices: list[tuple[int, str]] = field(default_factory=list)
    election_label: str = ""
    constituency_label: str = ""
    precinct_choices: list[tuple[int, str]] = field(default_factory=list)

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        return view_response(self, status)


@dataclass
class CandidateFormView:
    role: str
    csrf_token: str
    data: CandidateInput = field(default_factory=CandidateInput)
    errors: dict[str, str] = field(default_factory=dict)
    candidate_id: int | None = None
    race_choices: list[tuple[int, str]] = field(default_factory=list)
    race_label: str = ""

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
