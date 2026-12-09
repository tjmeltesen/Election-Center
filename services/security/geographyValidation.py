import re

from models.geographic.dependencies import GEOGRAPHY_LEVELS, GEOGRAPHY_PARENTS
from models.geographic import GeographyInput
from services.security.submissionValidation import normalize_name

NAME_LIMIT = 255
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


# a state code is exactly two plain letters, A to Z
def valid_state_code(code: str) -> bool:
    return len(code) == 2 and code.isascii() and code.isalpha()


# a unit name has to have something in it and fit the column
# it also can't have control characters
def valid_unit_name(name: str) -> bool:
    return (
        bool(name) and len(name) <= NAME_LIMIT and not _CONTROL_CHARACTERS.search(name)
    )


# a parent id is a positive whole number with plain digits only
# the length limit keeps it inside what the database column can hold
def valid_parent_id(parent_id: str) -> bool:
    return (
        parent_id.isascii()
        and parent_id.isdecimal()
        and len(parent_id) <= 10
        and 0 < int(parent_id) <= 2_147_483_647
    )


# checks one form submission and gives back the cleaned up input and its problems
# creating = true for a new unit, false for an edit
# edits preserve an omitted parent; supplied parents must be valid ids
# every problem is collected, field name -> message, and nothing is raised
# a field with a problem still comes back cleaned, but it shouldn't be trusted
# that way the caller can go on and check the other fields for conflicts too
def check_geography_input(
    level: str, data: GeographyInput, *, creating: bool = True
) -> tuple[GeographyInput, dict[str, str]]:
    if level not in GEOGRAPHY_LEVELS:
        raise ValueError("Unsupported geographic level")
    label = GEOGRAPHY_LEVELS[level]
    errors: dict[str, str] = {}

    # name: extra spaces squeezed out first
    # then it's required, short enough, and has no control characters
    name = normalize_name(data.name)
    if not name:
        errors["name"] = f"{label} name is required"
    elif len(name) > NAME_LIMIT:
        errors["name"] = f"{label} name must be at most {NAME_LIMIT} characters"
    elif not valid_unit_name(name):
        errors["name"] = f"{label} name contains characters that are not allowed"

    # code: only states have one, saved in capitals
    code = ""
    if level == "state":
        code = data.code.strip()
        if not valid_state_code(code):
            errors["code"] = "Enter a two-letter state code, like IA"
        code = code.upper()

    # parent: required on create, optional on edit
    parent_id = ""
    parent_level = GEOGRAPHY_PARENTS.get(level)
    if parent_level is not None and (creating or data.parent_id.strip()):
        parent_id = data.parent_id.strip()
        if not valid_parent_id(parent_id):
            errors["parent_id"] = f"Select a {GEOGRAPHY_LEVELS[parent_level].lower()}"

    # constituency: only precincts being edited, a new precinct starts unmapped
    # blank is fine (not mapped), anything else has to be a real id from the list
    # None means it wasn't sent, so it's passed along and the mapping stays as is
    constituency_id = None
    if level == "precinct" and not creating and data.constituency_id is not None:
        constituency_id = data.constituency_id.strip()
        if constituency_id and not valid_parent_id(constituency_id):
            errors["constituency_id"] = "Select a constituency from the list"

    return (
        GeographyInput(
            name=name, code=code, parent_id=parent_id, constituency_id=constituency_id
        ),
        errors,
    )
