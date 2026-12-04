from dataclasses import dataclass, field
from html import escape
from http import HTTPStatus
from urllib.parse import urlencode

from controllers.base.navigation import account_navigation
from controllers.base.rendering import render_page, template
from controllers.base.response import Response
from controllers.base.view_helpers import navigation_link, select_options
from models.voter_search import (
    DEFAULT_DIRECTION,
    DEFAULT_SORT,
    GeographyOption,
    GeographyOptions,
    VoterPage,
)
from services.internal.voterSearchService import ProfileField
from services.security.searchValidation import SearchRequest
from services.security.submissionValidation import (
    ALLOWED_STATUSES,
    normalize_account_status,
)

SEARCH_PATH = "/voters"
PROFILE_PATH = "/voters/profile"

COLUMNS = {
    "voter_id": "Voter ID",
    "name": "Name",
    "zip": "ZIP code",
    "precinct": "Precinct",
    "status": "Registration status",
}
_FILTER_LABELS = {
    "name": "Name",
    "voter_id": "Voter ID",
    "min_age": "Minimum age",
    "max_age": "Maximum age",
    "state_id": "State",
    "county_id": "County",
    "city_id": "City",
    "zip": "ZIP code",
    "precinct_id": "Precinct",
    "status": "Registration status",
}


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


def search_field_state(request: SearchRequest, name: str) -> dict[str, str]:
    error = request.errors.get(name, "")
    return {
        "name": name,
        "label": escape(_FILTER_LABELS[name]),
        "error": escape(error),
        "invalid": 'aria-invalid="true"' if error else "",
        "invalid_class": " invalid" if error else "",
    }


def render_text_field(
    request: SearchRequest,
    name: str,
    *,
    inputmode: str = "text",
    maxlength: int = 255,
) -> str:
    return template("voter_search/text_field.html").substitute(
        search_field_state(request, name),
        value=escape(request.values.get(name, ""), quote=True),
        inputmode=inputmode,
        maxlength=maxlength,
    )


def render_geography_options(
    choices: list[GeographyOption], selected: str, empty_label: str
) -> str:
    option = template("user_management/option.html")

    def render(choice_id: str, label: str) -> str:
        return option.substitute(
            value=escape(choice_id),
            label=escape(label),
            selected=" selected" if choice_id == selected else "",
        )

    html = [render("", empty_label)]
    groups: dict[str, list[str]] = {}
    for choice in choices:
        groups.setdefault(choice.group, []).append(render(str(choice.id), choice.label))
    for group, options in groups.items():
        if group:
            html.append(
                template("voter_search/optgroup.html").substitute(
                    label=escape(group), options="".join(options)
                )
            )
        else:
            html.extend(options)
    return "".join(html)


def render_select_field(request: SearchRequest, name: str, options: str) -> str:
    return template("voter_search/select_field.html").substitute(
        search_field_state(request, name), options=options
    )


def selected_status(request: SearchRequest) -> str:
    raw = request.values.get("status", "")
    return normalize_account_status(raw) or raw


def render_sort_headers(params: dict[str, str], result: VoterPage) -> str:
    header = template("voter_search/sort_header.html")
    cells = []
    for key, label in COLUMNS.items():
        active = key == result.sort
        next_direction = (
            "desc" if active and result.direction == "asc" else DEFAULT_DIRECTION
        )
        cells.append(
            header.substitute(
                label=escape(label),
                url=escape(search_url(params, sort=key, direction=next_direction)),
                aria_sort=(
                    ("ascending" if result.direction == "asc" else "descending")
                    if active
                    else "none"
                ),
                indicator=(
                    (" ▲" if result.direction == "asc" else " ▼") if active else ""
                ),
            )
        )
    return "".join(cells)


def render_result_rows(params: dict[str, str], result: VoterPage) -> str:
    row = template("voter_search/row.html")
    return "".join(
        row.substitute(
            voter_id=voter.voter_id,
            name=escape(voter.name),
            zip=escape(voter.zip or "—"),
            precinct=escape(voter.precinct or "—"),
            status=escape(voter.status),
            profile_url=escape(
                search_url(
                    params,
                    sort=result.sort,
                    direction=result.direction,
                    page=result.page,
                    path=PROFILE_PATH,
                    user_id=voter.voter_id,
                )
            ),
        )
        for voter in result.voters
    )


def render_results_table(params: dict[str, str], result: VoterPage) -> str:
    if not result.total:
        return template("voter_search/empty.html").template
    return template("voter_search/results.html").substitute(
        sort_label=escape(COLUMNS[result.sort]),
        direction_label="ascending" if result.direction == "asc" else "descending",
        headers=render_sort_headers(params, result),
        rows=render_result_rows(params, result),
    )


def render_pagination(params: dict[str, str], result: VoterPage) -> str:
    if result.pages <= 1:
        return ""

    def link(element_id: str, label: str, page: int) -> str:
        url = search_url(
            params, sort=result.sort, direction=result.direction, page=page
        )
        return navigation_link(element_id, label, url)

    return template("voter_search/pagination.html").substitute(
        page=result.page,
        pages=result.pages,
        previous=(
            link("previous-page", "Previous", result.page - 1)
            if result.page > 1
            else ""
        ),
        next=(
            link("next-page", "Next", result.page + 1)
            if result.page < result.pages
            else ""
        ),
    )


@dataclass
class VoterSearchView:
    request: SearchRequest
    role: str
    result: VoterPage | None = None
    options: GeographyOptions = field(default_factory=GeographyOptions)
    message: str = ""
    retry_url: str = ""
    title: str = "Voter search"

    def unit_name(self, key: str, value: str) -> str:
        choices = {
            "state_id": self.options.states,
            "county_id": self.options.counties,
            "city_id": self.options.cities,
            "precinct_id": self.options.precincts,
        }.get(key)
        if choices is None:
            return value
        for choice in choices:
            if str(choice.id) == value:
                return (
                    f"{choice.label} ({choice.group})" if choice.group else choice.label
                )
        return value

    def render_active_filters(self) -> str:
        """One removable chip per applied criterion (UC04-FR10)."""
        if not self.request.is_valid:
            return ""
        params = search_params(self.request)
        if not params:
            return ""
        chip = template("voter_search/filter_chip.html")
        chips = []
        for key, value in params.items():
            remaining = {k: v for k, v in params.items() if k != key}
            label = f"{_FILTER_LABELS[key]}: {self.unit_name(key, value)}"
            chips.append(
                chip.substitute(
                    label=escape(label),
                    remove_url=escape(
                        search_url(
                            remaining,
                            sort=self.request.sort,
                            direction=self.request.direction,
                        )
                    ),
                )
            )
        return template("voter_search/filters.html").substitute(chips="".join(chips))

    def render_error_summary(self) -> str:
        if not self.request.errors:
            return ""
        item = template("voter_search/error_item.html")
        fields = [name for name in _FILTER_LABELS if name in self.request.errors]
        items = [
            item.substitute(name=name, message=escape(self.request.errors[name]))
            for name in fields
        ]
        if "page" in self.request.errors:
            items.append(
                item.substitute(
                    name="voter-search-form",
                    message=escape(self.request.errors["page"]),
                )
            )
        return template("voter_search/error_summary.html").substitute(
            items="".join(items)
        )

    def render_hidden_sort(self) -> str:
        hidden = template("voter_search/hidden.html")
        values = []
        if self.request.sort != DEFAULT_SORT:
            values.append(
                hidden.substitute(name="sort", value=escape(self.request.sort))
            )
        if self.request.direction != DEFAULT_DIRECTION:
            values.append(
                hidden.substitute(name="dir", value=escape(self.request.direction))
            )
        return "".join(values)

    def status_message(self) -> str:
        if self.message:
            return self.message
        if self.request.errors:
            return "Correct the highlighted criteria and search again."
        result = self.result
        if result is None or not result.total:
            return "No results found."
        return f"Showing {result.first}–{result.last} of {result.total} voters"

    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        request, options, result = self.request, self.options, self.result
        params = search_params(request)
        values = request.values
        return render_page(
            "voter_search.html",
            status=status,
            navigation=account_navigation("voters", self.role),
            title=escape(self.title),
            error_summary=self.render_error_summary(),
            name_field=render_text_field(request, "name"),
            voter_id_field=render_text_field(
                request, "voter_id", inputmode="numeric", maxlength=10
            ),
            status_field=render_select_field(
                request,
                "status",
                select_options(
                    ALLOWED_STATUSES, selected_status(request), "Any status"
                ),
            ),
            min_age_field=render_text_field(
                request, "min_age", inputmode="numeric", maxlength=3
            ),
            max_age_field=render_text_field(
                request, "max_age", inputmode="numeric", maxlength=3
            ),
            state_field=render_select_field(
                request,
                "state_id",
                render_geography_options(
                    options.states, values.get("state_id", ""), "Any state"
                ),
            ),
            county_field=render_select_field(
                request,
                "county_id",
                render_geography_options(
                    options.counties, values.get("county_id", ""), "Any county"
                ),
            ),
            city_field=render_select_field(
                request,
                "city_id",
                render_geography_options(
                    options.cities, values.get("city_id", ""), "Any city"
                ),
            ),
            zip_field=render_text_field(
                request, "zip", inputmode="numeric", maxlength=5
            ),
            precinct_field=render_select_field(
                request,
                "precinct_id",
                render_geography_options(
                    options.precincts, values.get("precinct_id", ""), "Any precinct"
                ),
            ),
            hidden_sort=self.render_hidden_sort(),
            active_filters=self.render_active_filters(),
            message=escape(self.status_message()),
            retry=navigation_link("retry-search", "Retry", self.retry_url),
            results=render_results_table(params, result) if result is not None else "",
            pagination=render_pagination(params, result) if result is not None else "",
        )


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

    def render_profile_fields(self) -> str:
        if not self.fields:
            return ""
        field_template = template("voter_search/profile_field.html")
        return template("voter_search/profile.html").substitute(
            fields="".join(
                field_template.substitute(
                    label=escape(item.label), value=escape(item.value)
                )
                for item in self.fields
            )
        )

    def render_role_note(self) -> str:
        if not self.fields or self.role == "Administrator":
            return ""
        return template("voter_search/role_note.html").substitute(
            note=escape(
                "Contact details and full date of birth are visible to "
                "Administrators only."
            )
        )

    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        return render_page(
            "voter_profile.html",
            status=status,
            navigation=account_navigation("voters", self.role),
            title=escape(self.title),
            back_url=escape(self.back_url),
            message=escape(self.message),
            retry=navigation_link("retry-profile", "Retry", self.retry_url),
            profile=self.render_profile_fields(),
            role_note=self.render_role_note(),
        )
