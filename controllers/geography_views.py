from collections.abc import Sequence
from dataclasses import dataclass, field
from html import escape
from http import HTTPStatus

from controllers.base.navigation import account_navigation
from controllers.base.rendering import render_page, template
from controllers.base.response import Response
from controllers.geography_edit_views import (
    LEVEL_NOUNS,
    LEVEL_PLURALS,
    add_url,
    back_url,
    edit_url,
)
from models.geographic import (
    GEOGRAPHY_LEVELS,
    GEOGRAPHY_PARENTS,
    City,
    Constituency,
    County,
    Precinct,
    State,
)


def geography_tabs(active: str, city_id: str = "") -> str:
    """Render tabs, retaining the city between constituencies and precincts."""
    entries = [
        (
            level,
            back_url(level, city_id if GEOGRAPHY_PARENTS.get(level) == "city" else ""),
            LEVEL_PLURALS[level].capitalize(),
        )
        for level in ("state", "county", "city", "constituency", "precinct")
    ]
    item = template("navigation/item.html")
    items = "".join(
        item.substitute(
            url=escape(url),
            label=escape(label),
            active=" active" if section == active else "",
            current=' aria-current="page"' if section == active else "",
        )
        for section, url, label in entries
    )
    return template("geography/levels.html").substitute(items=items)


# holds everything the page needs
# role = who's looking, decides the top tabs
# level = the picked tab
# message = error text, blank means none
# title = the big heading
# states, counties, cities, precincts, constituencies = the rows to list on that tab
# state_choices, county_choices, city_choices, constituency_choices
# = every one of those, for the dropdowns and for showing parent names
# state_id, county_id, city_id = the parent picked in the filter, "" means no filter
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

    # the rows to list on the picked level, empty for tabs without a list
    def _items(self) -> Sequence[object]:
        lists: dict[str, Sequence[object]] = {
            "state": self.states,
            "county": self.counties,
            "city": self.cities,
            "precinct": self.precincts,
            "constituency": self.constituencies,
        }
        return lists.get(self.level, [])

    def _parent_id(self) -> str:
        parent = GEOGRAPHY_PARENTS.get(self.level)
        return {
            "state": self.state_id,
            "county": self.county_id,
            "city": self.city_id,
        }.get(parent or "", "")

    def _context(self) -> str:
        states = {str(unit.state_id): unit for unit in self.state_choices}
        counties = {str(unit.county_id): unit for unit in self.county_choices}
        cities = {str(unit.city_id): unit for unit in self.city_choices}
        city = cities.get(self.city_id)
        county = counties.get(str(city.county_id) if city else self.county_id)
        state = states.get(str(county.state_id) if county else self.state_id)
        levels = (
            ("state", state.state_name if state else "", ""),
            (
                "county",
                county.county_name if county else "",
                str(county.state_id) if county else "",
            ),
            (
                "city",
                city.city_name if city else "",
                str(city.county_id) if city else "",
            ),
        )
        crumbs = [(level, name, parent) for level, name, parent in levels if name]
        if not crumbs:
            return ""
        links = template("geography/context_link.html")
        parts = [
            links.substitute(url=escape(back_url(level, parent)), name=escape(name))
            for level, name, parent in crumbs[:-1]
        ]
        parts.append(escape(crumbs[-1][1]))
        return template("geography/context.html").substitute(path=" / ".join(parts))

    # builds the sentence under the heading
    def _summary(self) -> str:
        count = len(self._items())
        if count and self.level in LEVEL_NOUNS:
            singular, plural = LEVEL_NOUNS[self.level]
            return f"Showing {count} {singular if count == 1 else plural}."
        # find the nice name of the picked level
        label = GEOGRAPHY_LEVELS[self.level].lower()
        # a filter with no matches says so, otherwise show a placeholder
        if self._parent_id():
            return f"No {label} records match this filter."
        return f"No {label} records are available to configure yet."

    # builds a dropdown option for each choice, with the picked one selected
    def _options(
        self, empty_label: str, choices: list[tuple[int, str]], picked: str
    ) -> str:
        # load the html piece for one option
        option = template("user_management/option.html")
        # the first option means no filter, then one per choice
        entries = [
            ("", empty_label),
            *((str(value), label) for value, label in choices),
        ]
        return "".join(
            option.substitute(
                value=escape(value),
                label=escape(label),
                selected="selected" if value == picked else "",
            )
            for value, label in entries
        )

    # builds the filter form for every tab that has a parent, nothing for the others
    def _filter(self) -> str:
        # states are labeled by name, counties by name and state code
        # cities by name with their county and state code
        states = {state.state_id: state for state in self.state_choices}
        counties = {county.county_id: county for county in self.county_choices}
        if self.level == "county":
            name, label, empty = "state_id", "State", "All states"
            picked = self.state_id
            choices = [
                (state.state_id, f"{state.state_name} ({state.state_code})")
                for state in self.state_choices
            ]
        elif self.level == "city":
            name, label, empty = "county_id", "County", "All counties"
            picked = self.county_id
            choices = [
                (county.county_id, self._county_label(county, states))
                for county in self.county_choices
            ]
        elif self.level in ("precinct", "constituency"):
            name, label, empty = "city_id", "City", "All cities"
            picked = self.city_id
            choices = [
                (city.city_id, self._city_label(city, counties, states))
                for city in self.city_choices
            ]
        else:
            return ""
        # drop the dropdown into the filter form html and send it back
        return template("geography/filter.html").substitute(
            heading=escape(GEOGRAPHY_LEVELS[self.level].lower()),
            level=escape(self.level),
            label=label,
            name=name,
            options=self._options(empty, choices, picked),
            clear_url=escape(f"/geography?level={self.level}"),
        )

    # a county's name with its state code, like "Johnson, IA"
    def _county_label(self, county: County, states: dict[int, State]) -> str:
        state = states.get(county.state_id)
        return (
            f"{county.county_name}, {state.state_code}" if state else county.county_name
        )

    # a city's name with its county label, like "Iowa City (Johnson, IA)"
    def _city_label(
        self,
        city: City,
        counties: dict[int, County],
        states: dict[int, State],
    ) -> str:
        county = counties.get(city.county_id)
        if county is None:
            return city.city_name
        return f"{city.city_name} ({self._county_label(county, states)})"

    def _add_link(self) -> str:
        return template("geography/add_link.html").substitute(
            url=escape(add_url(self.level, self._parent_id())),
            noun=escape(GEOGRAPHY_LEVELS[self.level].lower()),
        )

    # builds the html rows for the picked level
    def _rows(self) -> str:
        builders = {
            "state": self._state_rows,
            "county": self._county_rows,
            "city": self._city_rows,
            "precinct": self._precinct_rows,
            "constituency": self._constituency_rows,
        }
        return builders[self.level]()

    # one row per state, text made safe with escape
    # each row ends with a link to that state's edit form
    def _state_rows(self) -> str:
        row = template("geography/state_row.html")
        return "".join(
            row.substitute(
                state_id=state.state_id,
                state_code=escape(state.state_code),
                state_name=escape(state.state_name),
                edit_url=escape(edit_url("state", state.state_id)),
            )
            for state in self.states
        )

    # one row per county, with its state's name
    # each row ends with a link to that county's edit form
    def _county_rows(self) -> str:
        states = {state.state_id: state.state_name for state in self.state_choices}
        row = template("geography/county_row.html")
        return "".join(
            row.substitute(
                county_id=county.county_id,
                county_name=escape(county.county_name),
                state_name=escape(states.get(county.state_id, "")),
                edit_url=escape(edit_url("county", county.county_id)),
            )
            for county in self.counties
        )

    # one row per city, with its county label
    # each row ends with a link to that city's edit form
    def _city_rows(self) -> str:
        states = {state.state_id: state for state in self.state_choices}
        counties = {county.county_id: county for county in self.county_choices}
        row = template("geography/city_row.html")
        return "".join(
            row.substitute(
                city_id=city.city_id,
                city_name=escape(city.city_name),
                county_name=escape(
                    self._county_label(counties[city.county_id], states)
                    if city.county_id in counties
                    else ""
                ),
                edit_url=escape(edit_url("city", city.city_id)),
            )
            for city in self.cities
        )

    # the city labels used by the precinct and constituency rows, by city id
    def _city_labels(self) -> dict[int, str]:
        states = {state.state_id: state for state in self.state_choices}
        counties = {county.county_id: county for county in self.county_choices}
        return {
            city.city_id: self._city_label(city, counties, states)
            for city in self.city_choices
        }

    # one row per precinct, with its city label and its constituency
    # a precinct that isn't mapped yet says Unassigned
    # each row ends with a link to that precinct's edit form
    def _precinct_rows(self) -> str:
        cities = self._city_labels()
        constituencies = {
            constituency.constituency_id: constituency.constituency_name
            for constituency in self.constituency_choices
        }
        row = template("geography/precinct_row.html")
        return "".join(
            row.substitute(
                precinct_name=escape(precinct.precinct_name),
                city_name=escape(cities.get(precinct.city_id, "")),
                constituency_name=escape(
                    constituencies.get(precinct.constituency_id, "Unassigned")
                    if precinct.constituency_id is not None
                    else "Unassigned"
                ),
                edit_url=escape(edit_url("precinct", precinct.precinct_id)),
            )
            for precinct in self.precincts
        )

    # one row per constituency, with its city label
    # each row ends with a link to that constituency's edit form
    def _constituency_rows(self) -> str:
        cities = self._city_labels()
        row = template("geography/constituency_row.html")
        return "".join(
            row.substitute(
                constituency_name=escape(constituency.constituency_name),
                city_name=escape(cities.get(constituency.city_id, "")),
                edit_url=escape(edit_url("constituency", constituency.constituency_id)),
            )
            for constituency in self.constituencies
        )

    # builds the table for the picked level, or nothing if there's no data to show
    def _table(self) -> str:
        # the caption and column names for each level that has a list
        tables = {
            "state": ("States, A to Z", ("Name", "Code", "Actions")),
            "county": (
                "Counties, A to Z",
                ("Name", "State", "Actions"),
            ),
            "city": ("Cities, A to Z", ("Name", "County", "Actions")),
            "precinct": (
                "Precincts, A to Z",
                ("Name", "City", "Constituency", "Actions"),
            ),
            "constituency": (
                "Electoral constituencies, A to Z",
                ("Name", "City", "Actions"),
            ),
        }
        if self.level not in tables or not self._items():
            return ""
        caption, columns = tables[self.level]
        # one header cell per column
        header = template("geography/header.html")
        headers = "".join(header.substitute(label=label) for label in columns)
        # drop the headers and rows into the table html and send it back
        return template("geography/table.html").substitute(
            caption=caption, headers=headers, rows=self._rows()
        )

    # puts the whole page together
    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        heading = LEVEL_PLURALS[self.level].capitalize()
        # fill in geography.html
        # top tabs first, with geography marked as current
        # then the status code
        # then each piece of text, made safe with escape
        # then the add link, filter and table, which are already built and safe
        return render_page(
            "geography.html",
            navigation=account_navigation("geography", self.role),
            status=status,
            title=escape(self.title),
            levels=geography_tabs(self.level, self.city_id),
            context=self._context(),
            heading=escape(heading),
            message=escape(self.message),
            summary=escape(self._summary()),
            add_link=self._add_link(),
            filter=self._filter(),
            table=self._table(),
        )
