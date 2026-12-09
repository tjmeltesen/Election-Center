"""Typed JSON page state for the browser-rendered UI."""

from dataclasses import dataclass, field
from http import HTTPStatus
from urllib.parse import urlencode

from controllers.base.response import Response
from models.voter_search import (
    DEFAULT_DIRECTION,
    DEFAULT_SORT,
    GeographyOptions,
    VoterPage,
)
from services.internal.voterSearchService import ProfileField
from services.security.searchValidation import SearchRequest


from controllers.base.presentation import view_response

SEARCH_PATH = "/voters"


PROFILE_PATH = "/voters/profile"


def search_params(request: SearchRequest) -> dict[str, str]:
    return request.criteria.as_params() if request.is_valid else dict(request.values)


def search_url(
    params: dict[str, str],
    *,
    sort: str = DEFAULT_SORT,
    direction: str = DEFAULT_DIRECTION,
    page: int = 1,
    path: str = SEARCH_PATH,
    **extra: str | int,
) -> str:
    query: dict[str, str | int] = dict(params)
    if sort != DEFAULT_SORT:
        query["sort"] = sort
    if direction != DEFAULT_DIRECTION:
        query["dir"] = direction
    if page != 1:
        query["page"] = page
    query.update(extra)
    return f"{path}?{urlencode(query)}" if query else path


@dataclass
class VoterSearchView:
    request: SearchRequest
    role: str
    result: VoterPage | None = None
    options: GeographyOptions = field(default_factory=GeographyOptions)
    message: str = ""
    retry_url: str = ""
    title: str = "Voter search"

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        return view_response(self, status)


SEARCH_QUERY = (
    "name",
    "voter_id",
    "min_age",
    "max_age",
    "state_id",
    "county_id",
    "city_id",
    "zip",
    "precinct_id",
    "status",
    "sort",
    "dir",
    "page",
)


def back_to_search_url(raw: dict[str, str | None]) -> str:
    params = {
        name: value.strip()
        for name in SEARCH_QUERY
        if (value := raw.get(name)) and value.strip()
    }
    return f"{SEARCH_PATH}?{urlencode(params)}" if params else SEARCH_PATH


@dataclass
class VoterProfileView:
    back_url: str = SEARCH_PATH
    role: str = ""
    fields: list[ProfileField] | None = None
    message: str = ""
    retry_url: str = ""
    title: str = "Voter profile"

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        return view_response(self, status)
