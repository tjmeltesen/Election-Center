"""Input checking for S3-UC02 election setup forms.

Mirrors geographyValidation: each check gives back the cleaned input and every
field problem at once, raising nothing, so callers can add duplicate checks.
"""

import re
from datetime import UTC, datetime, time

from models.elections.errors import (
    CandidateInput,
    ElectionInput,
    ElectionValidationError,
    RaceInput,
)
from services.security.submissionValidation import normalize_name, parsed_date
from services.timezones import CENTRAL, CENTRAL_TIME_ZONE, central_to_utc

# the longest title, office or candidate name that fits the columns
NAME_LIMIT = 255

# the longest biography or platform summary that gets saved
TEXT_LIMIT = 5000

# the most years an office can be held for
TERM_LENGTH_LIMIT = 10

# the most precincts one form submission can name
PRECINCT_LIMIT = 500

# characters that never belong in a name or title
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")

# the same, but line breaks and tabs are fine in long free text
_CONTROL_CHARACTERS_MULTILINE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# a time of day as HH:MM on a 24 hour clock
_TIME_PATTERN = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")


# a record id is a positive whole number that fits the database column
def valid_record_id(value: str) -> bool:
    return value.isascii() and value.isdecimal() and len(value) <= 10 and int(value) > 0


# checks a required single-line name field, giving back (cleaned, problem)
def _checked_name(value: str, label: str) -> tuple[str, str | None]:
    name = normalize_name(value)
    if not name:
        return name, f"{label} is required"
    if len(name) > NAME_LIMIT:
        return name, f"{label} must be at most {NAME_LIMIT} characters"
    if _CONTROL_CHARACTERS.search(name):
        return name, f"{label} contains characters that are not allowed"
    return name, None


# checks an optional multi-line free text field
def _checked_text(value: str, label: str) -> tuple[str, str | None]:
    text = value.strip()
    if len(text) > TEXT_LIMIT:
        return text, f"{label} must be at most {TEXT_LIMIT} characters"
    if _CONTROL_CHARACTERS_MULTILINE.search(text):
        return text, f"{label} contains characters that are not allowed"
    return text, None


# parses a HH:MM form value into a time of day, None if it isn't one
def parsed_time(value: str) -> time | None:
    if not _TIME_PATTERN.fullmatch(value):
        return None
    hours, minutes = value.split(":")
    return time(int(hours), int(minutes))


# checks the picked precincts, giving back (cleaned ids, problem)
def _checked_precincts(values: tuple[str, ...]) -> tuple[tuple[str, ...], str | None]:
    cleaned = tuple(value.strip() for value in values)
    if not cleaned:
        return cleaned, "Select at least one precinct"
    if len(cleaned) > PRECINCT_LIMIT:
        return cleaned, f"Select at most {PRECINCT_LIMIT} precincts"
    if any(not valid_record_id(value) for value in cleaned):
        return cleaned, "Select precincts from the list"
    if len(set(cleaned)) != len(cleaned):
        return cleaned, "Each precinct can only be picked once"
    return cleaned, None


# checks one election form and gives back (cleaned input, field errors)
# nothing raises, so the caller can add duplicate checks on top
def check_election_input(
    data: ElectionInput, *, creating: bool = True
) -> tuple[ElectionInput, dict[str, str]]:
    errors: dict[str, str] = {}

    # title: extra spaces squeezed out, required, short enough, plain text
    title, problem = _checked_name(data.title, "Election title")
    if problem is not None:
        errors["title"] = problem

    if data.time_zone not in ("UTC", CENTRAL_TIME_ZONE):
        errors["time_zone"] = "Select a supported time zone"

    polling_date = data.polling_date.strip()
    polling_day = parsed_date(polling_date) if polling_date else None
    today = datetime.now(CENTRAL if data.time_zone == CENTRAL_TIME_ZONE else UTC).date()
    if polling_day is None:
        errors["polling_date"] = "Enter the polling date as YYYY-MM-DD"
    elif creating and polling_day < today:
        errors["polling_date"] = "The polling date cannot be in the past"
    end_date = data.end_date.strip()
    closing_day = parsed_date(end_date) if end_date else polling_day
    if end_date and closing_day is None:
        errors["end_date"] = "Enter the closing date as YYYY-MM-DD"

    # start and end: real times of day, polls have to close after they open
    start_time = data.start_time.strip()
    end_time = data.end_time.strip()
    starts = parsed_time(start_time)
    ends = parsed_time(end_time)
    if starts is None:
        errors["start_time"] = "Enter the start time as HH:MM"
    if ends is None:
        errors["end_time"] = "Enter the end time as HH:MM"
    elif (
        starts is not None
        and polling_day is not None
        and closing_day is not None
        and datetime.combine(closing_day, ends) <= datetime.combine(polling_day, starts)
    ):
        errors["end_time"] = "The end time must be after the start time"
    if data.time_zone == CENTRAL_TIME_ZONE:
        for field, day, value in (
            ("start_time", polling_day, starts),
            ("end_time", closing_day, ends),
        ):
            if day is not None and value is not None and field not in errors:
                try:
                    central_to_utc(datetime.combine(day, value))
                except ValueError as error:
                    errors[field] = str(error)

    # precincts: at least one, each picked from the list, no repeats
    precinct_ids, problem = _checked_precincts(data.precinct_ids)
    if problem is not None:
        errors["precinct_ids"] = problem

    return (
        ElectionInput(
            title=title,
            polling_date=polling_date,
            start_time=start_time,
            end_time=end_time,
            precinct_ids=precinct_ids,
            end_date=end_date,
            time_zone=data.time_zone,
        ),
        errors,
    )


# same shape for race forms; an edit never moves a race, so its election
# and constituency are only checked on create
def check_race_input(
    data: RaceInput, *, creating: bool = True
) -> tuple[RaceInput, dict[str, str]]:
    errors: dict[str, str] = {}

    # election and constituency: only checked on create, picked from the lists
    election_id = data.election_id.strip()
    constituency_id = data.constituency_id.strip()
    if creating:
        if not valid_record_id(election_id):
            errors["election_id"] = "Select an election"
        if not valid_record_id(constituency_id):
            errors["constituency_id"] = "Select a constituency"

    # office and title: extra spaces squeezed out, required, plain text
    office_name, problem = _checked_name(data.office_name, "Office name")
    if problem is not None:
        errors["office_name"] = problem
    race_title, problem = _checked_name(data.race_title, "Race title")
    if problem is not None:
        errors["race_title"] = problem

    # term: a whole number of years, at least one
    term_length = data.term_length.strip()
    if (
        not term_length.isascii()
        or not term_length.isdecimal()
        or not 1 <= int(term_length) <= TERM_LENGTH_LIMIT
    ):
        errors["term_length"] = (
            f"Enter a term length from 1 to {TERM_LENGTH_LIMIT} years"
        )

    # precincts: same rules as an election's precincts
    precinct_ids, problem = _checked_precincts(data.precinct_ids)
    if problem is not None:
        errors["precinct_ids"] = problem

    return (
        RaceInput(
            election_id=election_id,
            constituency_id=constituency_id,
            office_name=office_name,
            race_title=race_title,
            term_length=term_length,
            precinct_ids=precinct_ids,
        ),
        errors,
    )


# same shape for candidate forms; an edit never moves a candidate, so their
# race is only checked on create
def check_candidate_input(
    data: CandidateInput, *, creating: bool = True
) -> tuple[CandidateInput, dict[str, str]]:
    errors: dict[str, str] = {}

    # race: only checked on create, picked from the list
    race_id = data.race_id.strip()
    if creating and not valid_record_id(race_id):
        errors["race_id"] = "Select a race"

    # name: extra spaces squeezed out, required, plain text
    full_name, problem = _checked_name(data.full_name, "Candidate name")
    if problem is not None:
        errors["full_name"] = problem

    # party: optional, but short and plain when it's given
    party_affiliation = normalize_name(data.party_affiliation)
    if len(party_affiliation) > NAME_LIMIT:
        errors["party_affiliation"] = (
            f"Party affiliation must be at most {NAME_LIMIT} characters"
        )
    elif _CONTROL_CHARACTERS.search(party_affiliation):
        errors["party_affiliation"] = (
            "Party affiliation contains characters that are not allowed"
        )

    # biography and platform: optional free text, line breaks are fine
    biography, problem = _checked_text(data.biography, "Biography")
    if problem is not None:
        errors["biography"] = problem
    platform_summary, problem = _checked_text(data.platform_summary, "Platform summary")
    if problem is not None:
        errors["platform_summary"] = problem

    return (
        CandidateInput(
            race_id=race_id,
            full_name=full_name,
            party_affiliation=party_affiliation,
            biography=biography,
            platform_summary=platform_summary,
        ),
        errors,
    )


# the same checks, but a problem raises instead of coming back
def validate_election_input(
    data: ElectionInput, *, creating: bool = True
) -> ElectionInput:
    clean, errors = check_election_input(data, creating=creating)
    if errors:
        raise ElectionValidationError(errors)
    return clean


def validate_race_input(data: RaceInput, *, creating: bool = True) -> RaceInput:
    clean, errors = check_race_input(data, creating=creating)
    if errors:
        raise ElectionValidationError(errors)
    return clean


def validate_candidate_input(
    data: CandidateInput, *, creating: bool = True
) -> CandidateInput:
    clean, errors = check_candidate_input(data, creating=creating)
    if errors:
        raise ElectionValidationError(errors)
    return clean
