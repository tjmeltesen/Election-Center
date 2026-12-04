from dataclasses import dataclass, field
from html import escape
from http import HTTPStatus

from controllers.base.navigation import account_navigation
from controllers.base.rendering import render_page, template
from controllers.base.response import Response
from models.geographic import GEOGRAPHY_LEVELS, GEOGRAPHY_PARENTS
from models.geographic import GeographyInput
from services.security.geographyValidation import valid_parent_id

# singular/plural labels for geography levels
LEVEL_NOUNS = {
    "state": ("state", "states"),
    "county": ("county", "counties"),
    "city": ("city", "cities"),
    "precinct": ("precinct", "precincts"),
    "constituency": ("constituency", "constituencies"),
}
LEVEL_PLURALS = {level: plural for level, (_, plural) in LEVEL_NOUNS.items()}


# the attribute that highlights a field with an error, blank when the field is fine
def _invalid(errors: dict[str, str], name: str) -> str:
    return 'aria-invalid="true"' if name in errors else ""


# the link back to the list for one level
def back_url(level: str, parent_id: str = "") -> str:
    """Return the list URL, scoped to the parent when available."""
    url = f"/geography?level={level}"
    parent = GEOGRAPHY_PARENTS.get(level)
    if parent and valid_parent_id(parent_id):
        url += f"&{parent}_id={parent_id}"
    return url


# the link to the add form for one level
def add_url(level: str, parent_id: str = "") -> str:
    """Return the create form URL with a preselected parent when available."""
    url = f"/geography/new?level={level}"
    if level in GEOGRAPHY_PARENTS and valid_parent_id(parent_id):
        url += f"&parent_id={parent_id}"
    return url


# the link to the edit form for one unit
def edit_url(level: str, unit_id: int) -> str:
    return f"/geography/edit?level={level}&unit_id={unit_id}"


# the link to the delete page for one unit
def delete_url(level: str, unit_id: int) -> str:
    return f"/geography/delete?level={level}&unit_id={unit_id}"


# holds everything the add and edit form needs
# role = who's looking, decides the top tabs
# level = which kind of unit is being added or edited
# csrf_token = the hidden token that proves the form came from this site
# data = what's typed in the fields, so a failed save keeps it
# errors = field name -> message, "save" is for problems that don't belong to a field
# unit_id = the unit being edited, None means the form is adding a new one
# parent_choices = (id, label) for the parent dropdown, empty for levels with no parent
# mapping_choices = (id, name) for the constituency dropdown, only on a precinct edit
# dependency_note = a line saying what depends on the unit, only on an edit form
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

    def _delete_section(self) -> str:
        if self.unit_id is None:
            return ""
        noun = escape(GEOGRAPHY_LEVELS[self.level].lower())
        return template("geography/dependency_note.html").substitute(
            note=escape(self.dependency_note),
            noun=noun,
            delete_link=template("geography/delete_link.html").substitute(
                url=escape(delete_url(self.level, self.unit_id)),
                noun=noun,
            ),
            related=(
                template("geography/city_links.html").substitute(city_id=self.unit_id)
                if self.level == "city"
                else ""
            ),
        )

    # builds the fields only some levels have
    # states have a code
    # a precinct being edited has a constituency dropdown, with the typed pick kept
    def _extra_fields(self) -> str:
        if self.level == "precinct" and self.unit_id is not None:
            picked = self.data.constituency_id or ""
            option = template("user_management/option.html")
            options = "".join(
                option.substitute(
                    value=str(value),
                    label=escape(label),
                    selected="selected" if str(value) == picked else "",
                )
                for value, label in self.mapping_choices
            )
            return template("geography/constituency_field.html").substitute(
                options=options,
                constituency_error=escape(self.errors.get("constituency_id", "")),
                constituency_invalid=_invalid(self.errors, "constituency_id"),
            )
        if self.level != "state":
            return ""
        return template("geography/code_field.html").substitute(
            code=escape(self.data.code),
            code_error=escape(self.errors.get("code", "")),
            code_invalid=_invalid(self.errors, "code"),
        )

    # builds the parent field for levels that live under another level
    # adding gets a dropdown with the typed choice kept selected
    # editing gets a plain line, a unit can't be moved to a different parent
    def _parent_field(self) -> str:
        parent_level = GEOGRAPHY_PARENTS.get(self.level)
        if parent_level is None:
            return ""
        parent_label = GEOGRAPHY_LEVELS[parent_level]
        if self.unit_id is not None:
            labels = {str(value): label for value, label in self.parent_choices}
            return template("geography/parent_note.html").substitute(
                parent_label=escape(parent_label),
                value=escape(labels.get(self.data.parent_id, "")),
            )
        option = template("user_management/option.html")
        entries = [(str(value), label) for value, label in self.parent_choices]
        options = "".join(
            option.substitute(
                value=escape(value),
                label=escape(label),
                selected="selected" if value == self.data.parent_id else "",
            )
            for value, label in entries
        )
        return template("geography/parent_field.html").substitute(
            parent_label=escape(parent_label),
            parent_noun=escape(parent_label.lower()),
            options=options,
            parent_error=escape(self.errors.get("parent_id", "")),
            parent_invalid=_invalid(self.errors, "parent_id"),
        )

    # builds the hidden field that says which unit is being edited
    # an add form doesn't have one
    def _unit_field(self) -> str:
        if self.unit_id is None:
            return ""
        return template("geography/unit_field.html").substitute(unit_id=self.unit_id)

    # puts the whole form page together
    # adding posts to /geography/new, editing posts to /geography/edit
    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        label = GEOGRAPHY_LEVELS[self.level]
        editing = self.unit_id is not None
        # one list item per error, field errors and save errors alike
        # a field error also gets a line asking them to fix the highlighted fields
        error_template = template("geography/error.html")
        error_summary = "".join(
            error_template.substitute(message=escape(message))
            for message in self.errors.values()
        )
        if any(name != "save" for name in self.errors):
            error_summary = (
                template("geography/error_prompt.html").substitute() + error_summary
            )
        # fill in form.html, every piece of text is made safe with escape
        return render_page(
            "geography/form.html",
            navigation=account_navigation("geography", self.role),
            status=status,
            title=escape(f"{'Edit' if editing else 'Add'} {label.lower()}"),
            action="/geography/edit" if editing else "/geography/new",
            back_url=escape(back_url(self.level, self.data.parent_id)),
            plural=escape(LEVEL_PLURALS[self.level]),
            delete_section=self._delete_section(),
            precinct_manage=(
                template("geography/precinct_manage_link.html").substitute(
                    precinct_id=self.unit_id
                )
                if editing and self.level == "precinct" and self.role == "Administrator"
                else ""
            ),
            precinct_mapping_help=(
                "Save the precinct, then open Edit to map it to a constituency."
                if not editing and self.level == "precinct"
                else ""
            ),
            error_summary=error_summary,
            csrf_token=escape(self.csrf_token),
            level=escape(self.level),
            unit_field=self._unit_field(),
            parent_field=self._parent_field(),
            label=escape(label),
            name=escape(self.data.name),
            name_error=escape(self.errors.get("name", "")),
            name_invalid=_invalid(self.errors, "name"),
            extra_fields=self._extra_fields(),
        )


# the wording for each way a save can end
# outcome -> title ending, sentence ending, status code
RESULT_OUTCOMES = {
    "added": ("added", "was saved.", HTTPStatus.CREATED),
    "updated": ("updated", "was updated.", HTTPStatus.OK),
    "unchanged": ("not changed", "was not changed.", HTTPStatus.OK),
    "deleted": ("deleted", "was deleted.", HTTPStatus.OK),
}


# holds what the page after a successful save needs
# role = who's looking, decides the top tabs
# level = which kind of unit was saved
# name = the name that was saved
# outcome = added, updated, deleted, or unchanged when the edit changed nothing
@dataclass
class GeographyResultView:
    role: str
    level: str
    name: str
    outcome: str = "added"
    parent_id: str = ""

    # puts the success page together
    # added is a 201 created, the other two are a plain 200
    def render(self, status: HTTPStatus | None = None) -> Response:
        label = GEOGRAPHY_LEVELS[self.level]
        title_end, message_end, default_status = RESULT_OUTCOMES[self.outcome]
        return render_page(
            "geography/result.html",
            navigation=account_navigation("geography", self.role),
            status=default_status if status is None else status,
            title=escape(f"{label} {title_end}"),
            message=escape(f"{label} {self.name} {message_end}"),
            noun=escape(label.lower()),
            plural=escape(LEVEL_PLURALS[self.level]),
            add_url=escape(add_url(self.level, self.parent_id)),
            back_url=escape(back_url(self.level, self.parent_id)),
        )
