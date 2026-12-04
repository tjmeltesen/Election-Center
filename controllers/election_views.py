from dataclasses import dataclass, field
from html import escape
from http import HTTPStatus

from controllers.base.navigation import account_navigation
from controllers.base.rendering import render_page, template, utc_time
from controllers.base.response import Response
from models.elections import (
    Candidate,
    CandidateInput,
    Election,
    ElectionInput,
    Race,
    RaceInput,
)

# the three tabs of the election setup page, url value -> shown name
ELECTION_TABS: dict[str, str] = {
    "elections": "Elections",
    "races": "Races",
    "candidates": "Candidates",
}

# singular and plural names for each tab
TAB_NOUNS = {
    "elections": ("election", "elections"),
    "races": ("race", "races"),
    "candidates": ("candidate", "candidates"),
}


# the link to one tab of the dashboard
def tab_url(tab: str) -> str:
    return "/elections" if tab == "elections" else f"/elections?tab={tab}"


# the links to the add forms, one per tab
ADD_URLS = {
    "elections": "/elections/new",
    "races": "/elections/races/new",
    "candidates": "/elections/candidates/new",
}


# the link to one election's edit form
def election_edit_url(election_id: int) -> str:
    return f"/elections/edit?election_id={election_id}"


# the link to one race's edit form
def race_edit_url(race_id: int) -> str:
    return f"/elections/races/edit?race_id={race_id}"


def race_release_url(race_id: int) -> str:
    return f"/elections/races/release?race_id={race_id}"


# the link to one candidate's edit form
def candidate_edit_url(candidate_id: int) -> str:
    return f"/elections/candidates/edit?candidate_id={candidate_id}"


# the link to the delete page for one election, race or candidate
def delete_url(kind: str, record_id: int) -> str:
    return f"/elections/delete?kind={kind}&record_id={record_id}"


# the attribute that highlights a field with an error, blank when the field is fine
def _invalid(errors: dict[str, str], name: str) -> str:
    return 'aria-invalid="true"' if name in errors else ""


# builds a dropdown option for each choice, with the picked one selected
def _options(choices: list[tuple[int, str]], picked: str) -> str:
    option = template("user_management/option.html")
    return "".join(
        option.substitute(
            value=str(value),
            label=escape(label),
            selected="selected" if str(value) == picked else "",
        )
        for value, label in choices
    )


# holds everything the election setup dashboard needs: the rows and labels
# for the picked tab, the filter choices, and the typed filter values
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

    # builds the row of tabs (Elections, Races, Candidates)
    def _tabs(self) -> str:
        item = template("navigation/item.html")
        items = "".join(
            item.substitute(
                url=escape(tab_url(slug)),
                label=escape(label),
                active=" active" if slug == self.tab else "",
                current=' aria-current="page"' if slug == self.tab else "",
            )
            for slug, label in ELECTION_TABS.items()
        )
        return template("election/tabs.html").substitute(items=items)

    # the rows to list on the picked tab
    def _items(self) -> list[object]:
        lists: dict[str, list[object]] = {
            "elections": list(self.elections),
            "races": list(self.races),
            "candidates": list(self.candidates),
        }
        return lists[self.tab]

    # true when the picked tab has a filter typed in
    def _filtered(self) -> bool:
        return bool(
            (
                self.tab == "elections"
                and (self.status or self.polling_date or self.title_filter)
            )
            or (self.tab == "races" and (self.election_id or self.office))
            or (self.tab == "candidates" and self.race_id)
        )

    # builds the sentence under the heading
    def _summary(self) -> str:
        if self.tab == "candidates" and not self.race_id:
            return "Select a race to view its candidates."
        count = len(self._items())
        singular, plural = TAB_NOUNS[self.tab]
        if count:
            return f"Showing {count} {singular if count == 1 else plural}."
        if self._filtered():
            return f"No {singular} records match this filter."
        return f"No {singular} records are available yet."

    # the link to add a record on the picked tab, only administrators get one
    def _add_link(self) -> str:
        if self.role != "Administrator":
            return ""
        singular, _ = TAB_NOUNS[self.tab]
        return template("election/add_link.html").substitute(
            url=escape(ADD_URLS[self.tab]), noun=escape(singular)
        )

    # one dropdown for the filter form
    def _filter_select(
        self,
        name: str,
        label: str,
        empty: str,
        choices: list[tuple[str, str]],
        picked: str,
    ) -> str:
        option = template("user_management/option.html")
        entries = [("", empty), *choices]
        options = "".join(
            option.substitute(
                value=escape(value),
                label=escape(text),
                selected="selected" if value == picked else "",
            )
            for value, text in entries
        )
        return template("election/filter_select.html").substitute(
            name=name, label=label, options=options
        )

    # one text or date input for the filter form
    def _filter_input(self, name: str, label: str, kind: str, value: str) -> str:
        return template("election/filter_input.html").substitute(
            name=name, label=label, type=kind, value=escape(value)
        )

    # builds the filter form for the picked tab
    def _filter(self) -> str:
        if self.tab == "elections":
            fields = (
                self._filter_select(
                    "status",
                    "Status",
                    "All statuses",
                    [(status, status) for status in self.statuses],
                    self.status,
                )
                + self._filter_input(
                    "date", "Polling date (UTC)", "date", self.polling_date
                )
                + self._filter_input("q", "Title contains", "text", self.title_filter)
            )
        elif self.tab == "races":
            fields = self._filter_select(
                "election_id",
                "Election",
                "All elections",
                [(str(value), label) for value, label in self.election_choices],
                self.election_id,
            ) + self._filter_input("office", "Office contains", "text", self.office)
        else:
            fields = self._filter_select(
                "race_id",
                "Race",
                "Select a race",
                [(str(value), label) for value, label in self.race_choices],
                self.race_id,
            )
        return template("election/filter.html").substitute(
            heading=escape(ELECTION_TABS[self.tab].lower()),
            tab=escape(self.tab),
            fields=fields,
            clear_url=escape(tab_url(self.tab)),
        )

    # one row per election
    def _election_rows(self) -> str:
        row = template("election/election_row.html")
        return "".join(
            row.substitute(
                election_id=election.election_id,
                name=escape(election.name),
                start_time=utc_time(election.start_date),
                end_time=utc_time(election.end_date),
                status=escape(election.election_status),
                precincts=self.election_precincts.get(election.election_id, 0),
                edit_url=escape(election_edit_url(election.election_id)),
            )
            for election in self.elections
        )

    # one row per race, with its election and constituency names
    def _race_rows(self) -> str:
        row = template("election/race_row.html")
        return "".join(
            row.substitute(
                race_id=race.race_id,
                race_title=escape(race.name),
                office_name=escape(race.office_name or ""),
                election_name=escape(self.election_names.get(race.election_id, "")),
                constituency_name=escape(
                    self.constituency_names.get(race.constituency_id or 0, "")
                ),
                term_length=race.term_length_years or "",
                unopposed="Yes" if race.unopposed else "No",
                precincts=self.race_precincts.get(race.race_id, 0),
                edit_url=escape(race_edit_url(race.race_id)),
                release_url=escape(race_release_url(race.race_id)),
            )
            for race in self.races
        )

    # one row per candidate, with long text in an expandable detail
    def _candidate_rows(self) -> str:
        row = template("election/candidate_row.html")
        return "".join(
            row.substitute(
                full_name=escape(candidate.name),
                party_affiliation=escape(candidate.party_affiliation or "None"),
                biography=escape(candidate.biography or "None"),
                platform_summary=escape(candidate.platform_summary or "None"),
                display_order=candidate.display_order,
                vote_count=candidate.vote_count,
                edit_url=escape(candidate_edit_url(candidate.candidate_id)),
            )
            for candidate in self.candidates
        )

    # builds the table for the picked tab, or nothing if there's no data to show
    def _table(self) -> str:
        tables = {
            "elections": (
                "Elections, newest first",
                (
                    "Title",
                    "Polling date (UTC)",
                    "Opens (UTC)",
                    "Closes (UTC)",
                    "Status",
                    "Precincts",
                    "Actions",
                ),
                self._election_rows,
            ),
            "races": (
                "Electoral races",
                (
                    "Race title",
                    "Office",
                    "Election",
                    "Constituency",
                    "Term (years)",
                    "Unopposed",
                    "Precincts",
                    "Actions",
                ),
                self._race_rows,
            ),
            "candidates": (
                "Candidates, A to Z",
                (
                    "Full name",
                    "Party",
                    "Ballot order",
                    "No. Votes",
                    "Actions",
                ),
                self._candidate_rows,
            ),
        }
        if not self._items():
            return ""
        caption, columns, rows = tables[self.tab]
        header = template("geography/header.html")
        headers = "".join(header.substitute(label=label) for label in columns)
        return template("election/table.html").substitute(
            caption=caption, headers=headers, rows=rows()
        )

    # puts the whole page together
    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        return render_page(
            "election.html",
            navigation=account_navigation("elections", self.role),
            status=status,
            title=escape(self.title),
            tabs=self._tabs(),
            heading=escape(ELECTION_TABS[self.tab]),
            message=escape(self.message),
            summary=escape(self._summary()),
            add_link=self._add_link(),
            filter=self._filter(),
            table=self._table(),
        )


# shared form pieces: the error summary, hidden fields and field partials
class _FormPieces:
    def __init__(self, errors: dict[str, str]) -> None:
        self.errors = errors

    # one list item per error, plus a fix-the-highlighted-fields prompt
    def error_summary(self) -> str:
        error_template = template("geography/error.html")
        summary = "".join(
            error_template.substitute(message=escape(message))
            for message in self.errors.values()
        )
        if any(name != "save" for name in self.errors):
            summary = template("geography/error_prompt.html").substitute() + summary
        return summary

    def hidden(self, name: str, value: str) -> str:
        return template("election/hidden_field.html").substitute(
            name=name, value=escape(value)
        )

    def text(
        self,
        name: str,
        label: str,
        value: str,
        kind: str = "text",
        attributes: str = 'maxlength="255" required',
    ) -> str:
        return template("election/text_field.html").substitute(
            name=name,
            label=label,
            type=kind,
            value=escape(value),
            attributes=attributes,
            error=escape(self.errors.get(name, "")),
            invalid=_invalid(self.errors, name),
        )

    def textarea(self, name: str, label: str, value: str) -> str:
        return template("election/textarea_field.html").substitute(
            name=name,
            label=label,
            value=escape(value),
            error=escape(self.errors.get(name, "")),
            invalid=_invalid(self.errors, name),
        )

    def select(
        self,
        name: str,
        label: str,
        noun: str,
        choices: list[tuple[int, str]],
        picked: str,
    ) -> str:
        return template("election/select_field.html").substitute(
            name=name,
            label=label,
            noun=noun,
            options=_options(choices, picked),
            error=escape(self.errors.get(name, "")),
            invalid=_invalid(self.errors, name),
        )

    # a line for a value an edit can't change, like a race's election
    def locked(self, name: str, label: str, value: str) -> str:
        return template("election/locked_field.html").substitute(
            name=name, label=label, value=escape(value)
        )

    # the precinct picker: a dropdown over every choice plus the picked list,
    # each pick carrying a hidden precinct_ids input the form posts
    def precincts(self, choices: list[tuple[int, str]], picked: tuple[str, ...]) -> str:
        options = _options(choices, "")
        labels = {str(value): label for value, label in choices}
        item = template("election/precinct_item.html")
        items = "".join(
            item.substitute(
                value=escape(value),
                # a pick that isn't a known precinct still shows, so it can be removed
                label=escape(labels.get(value, f"Unknown precinct {value}")),
            )
            for value in picked
        )
        return template("election/precincts_field.html").substitute(
            options=options,
            items=items,
            error=escape(self.errors.get("precinct_ids", "")),
            invalid=_invalid(self.errors, "precinct_ids"),
        )


# fills in the shared form page
def _form_page(
    role: str,
    title: str,
    action: str,
    back_tab: str,
    csrf_token: str,
    hidden_fields: str,
    fields: str,
    error_summary: str,
    status: HTTPStatus,
    record_id: int | None = None,
) -> Response:
    singular, plural = TAB_NOUNS[back_tab]
    # only an edit form has a delete link
    delete_link = (
        template("election/delete_link.html").substitute(
            url=escape(delete_url(back_tab, record_id)), noun=escape(singular)
        )
        if record_id is not None
        else ""
    )
    return render_page(
        "election/form.html",
        navigation=account_navigation("elections", role),
        status=status,
        title=escape(title),
        action=action,
        back_url=escape(tab_url(back_tab)),
        plural=escape(plural),
        error_summary=error_summary,
        csrf_token=escape(csrf_token),
        hidden_fields=hidden_fields,
        fields=fields,
        delete_link=delete_link,
    )


# the election add/edit form; election_id None means the form is adding one
@dataclass
class ElectionFormView:
    role: str
    csrf_token: str
    data: ElectionInput = field(default_factory=ElectionInput)
    errors: dict[str, str] = field(default_factory=dict)
    election_id: int | None = None
    precinct_choices: list[tuple[int, str]] = field(default_factory=list)

    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        editing = self.election_id is not None
        pieces = _FormPieces(self.errors)
        hidden_fields = (
            pieces.hidden("election_id", str(self.election_id)) if editing else ""
        )
        fields = (
            pieces.text("title", "Election title", self.data.title)
            + pieces.text(
                "polling_date",
                "Polling date (UTC)",
                self.data.polling_date,
                "date",
                "required",
            )
            + pieces.text(
                "start_time",
                "Polls open (UTC)",
                self.data.start_time,
                "time",
                "required",
            )
            + pieces.text(
                "end_time",
                "Polls close (UTC)",
                self.data.end_time,
                "time",
                "required",
            )
            + pieces.precincts(self.precinct_choices, self.data.precinct_ids)
        )
        return _form_page(
            self.role,
            f"{'Edit' if editing else 'Add'} election",
            "/elections/edit" if editing else "/elections/new",
            "elections",
            self.csrf_token,
            hidden_fields,
            fields,
            pieces.error_summary(),
            status,
            self.election_id,
        )


# the race add/edit form; adding uses the choice lists, editing shows the
# fixed election and constituency labels instead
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

    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        editing = self.race_id is not None
        pieces = _FormPieces(self.errors)
        hidden_fields = pieces.hidden("race_id", str(self.race_id)) if editing else ""
        # a race can't be moved, so an edit shows plain lines, not dropdowns
        if editing:
            placement = pieces.locked(
                "election", "Election", self.election_label
            ) + pieces.locked("constituency", "Constituency", self.constituency_label)
        else:
            placement = pieces.select(
                "election_id",
                "Election",
                "an election",
                self.election_choices,
                self.data.election_id,
            ) + pieces.select(
                "constituency_id",
                "Constituency",
                "a constituency",
                self.constituency_choices,
                self.data.constituency_id,
            )
        fields = (
            placement
            + pieces.text("office_name", "Office name", self.data.office_name)
            + pieces.text("race_title", "Race title", self.data.race_title)
            + pieces.text(
                "term_length",
                "Term length (years)",
                self.data.term_length,
                "number",
                'min="1" max="10" required',
            )
            + pieces.precincts(self.precinct_choices, self.data.precinct_ids)
        )
        return _form_page(
            self.role,
            f"{'Edit' if editing else 'Add'} race",
            "/elections/races/edit" if editing else "/elections/races/new",
            "races",
            self.csrf_token,
            hidden_fields,
            fields,
            pieces.error_summary(),
            status,
            self.race_id,
        )


# the candidate add/edit form; adding uses the race dropdown, editing shows
# the fixed race label instead
@dataclass
class CandidateFormView:
    role: str
    csrf_token: str
    data: CandidateInput = field(default_factory=CandidateInput)
    errors: dict[str, str] = field(default_factory=dict)
    candidate_id: int | None = None
    race_choices: list[tuple[int, str]] = field(default_factory=list)
    race_label: str = ""

    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        editing = self.candidate_id is not None
        pieces = _FormPieces(self.errors)
        hidden_fields = (
            pieces.hidden("candidate_id", str(self.candidate_id)) if editing else ""
        )
        # a candidate can't be moved, so an edit shows their race as a plain line
        if editing:
            race_field = pieces.locked("race", "Race", self.race_label)
        else:
            race_field = pieces.select(
                "race_id", "Race", "a race", self.race_choices, self.data.race_id
            )
        fields = (
            race_field
            + pieces.text("full_name", "Full name", self.data.full_name)
            + pieces.text(
                "party_affiliation",
                "Party affiliation",
                self.data.party_affiliation,
                "text",
                'maxlength="255"',
            )
            + pieces.textarea("biography", "Biography", self.data.biography)
            + pieces.textarea(
                "platform_summary", "Platform summary", self.data.platform_summary
            )
        )
        return _form_page(
            self.role,
            f"{'Edit' if editing else 'Add'} candidate",
            "/elections/candidates/edit" if editing else "/elections/candidates/new",
            "candidates",
            self.csrf_token,
            hidden_fields,
            fields,
            pieces.error_summary(),
            status,
            self.candidate_id,
        )


# outcome -> title ending, sentence ending, status code
RESULT_OUTCOMES = {
    "added": ("added", "was saved.", HTTPStatus.CREATED),
    "updated": ("updated", "was updated.", HTTPStatus.OK),
    "unchanged": ("not changed", "was not changed.", HTTPStatus.OK),
    "deleted": ("deleted", "was deleted.", HTTPStatus.OK),
    "released": ("released", "was released.", HTTPStatus.OK),
}


# the page after a successful save: what was saved and how it ended
@dataclass
class ElectionResultView:
    role: str
    tab: str
    name: str
    outcome: str = "added"

    def render(self) -> Response:
        singular, plural = TAB_NOUNS[self.tab]
        title_end, message_end, status = RESULT_OUTCOMES[self.outcome]
        label = singular.capitalize()
        return render_page(
            "election/result.html",
            navigation=account_navigation("elections", self.role),
            status=status,
            title=escape(f"{label} {title_end}"),
            message=escape(f"{label} {self.name} {message_end}"),
            noun=escape(singular),
            plural=escape(plural),
            add_url=escape(ADD_URLS[self.tab]),
            back_url=escape(tab_url(self.tab)),
        )
