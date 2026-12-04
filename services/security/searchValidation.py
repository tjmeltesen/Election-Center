import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from models.voter_search import (
    DEFAULT_DIRECTION,
    DEFAULT_SORT,
    GEOGRAPHY_LEVELS,
    SORT_COLUMNS,
    SORT_DIRECTIONS,
    VoterSearchCriteria,
    geography_parents,
)
from services.security.submissionValidation import (
    normalize_account_status,
    normalize_name,
    valid_zip,
)

SEARCH_FIELDS = (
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
)
MAX_TEXT_LENGTH = 255
MAX_AGE = 130
MAX_ID = 2_147_483_647
MAX_PAGE = 1_000_000

_DIGITS = re.compile(r"[0-9]{1,10}")


@dataclass
class SearchRequest:
    criteria: VoterSearchCriteria = field(default_factory=VoterSearchCriteria)
    values: dict[str, str] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    page: int = 1
    sort: str = DEFAULT_SORT
    direction: str = DEFAULT_DIRECTION

    @property
    def is_valid(self) -> bool:
        return not self.errors


def parse_bounded_number(value: str, maximum: int) -> int | None:
    if not _DIGITS.fullmatch(value):
        return None
    number = int(value)
    return number if number <= maximum else None


def parse_search_name(value: str) -> str:
    name = normalize_name(value)
    if len(name) > MAX_TEXT_LENGTH:
        raise ValueError(f"Name must be at most {MAX_TEXT_LENGTH} characters")
    return name


def parse_voter_id(value: str) -> int | None:
    number = parse_bounded_number(value, MAX_ID)
    return number if number is not None and number >= 1 else None


def require_voter_id(value: str) -> int:
    number = parse_voter_id(value)
    if number is None:
        raise ValueError("Voter ID must be a positive whole number")
    return number


def age_parser(label: str) -> Callable[[str], int]:
    def check(value: str) -> int:
        number = parse_bounded_number(value, MAX_AGE)
        if number is None:
            raise ValueError(f"{label} must be a whole number from 0 to {MAX_AGE}")
        return number

    return check


def geography_id_parser(level: str) -> Callable[[str], int]:
    def check(value: str) -> int:
        number = parse_bounded_number(value, MAX_ID)
        if number is None or number < 1:
            raise ValueError(f"Select a {level} from the list")
        return number

    return check


def parse_search_zip(value: str) -> str:
    if not valid_zip(value):
        raise ValueError("ZIP code must be exactly five digits")
    return value


def parse_search_status(value: str) -> str:
    status = normalize_account_status(value)
    if status is None:
        raise ValueError("Select a registration status from the list")
    return status


_FIELD_RULES: dict[str, Callable[[str], object]] = {
    "name": parse_search_name,
    "voter_id": require_voter_id,
    "min_age": age_parser("Minimum age"),
    "max_age": age_parser("Maximum age"),
    "state_id": geography_id_parser("state"),
    "county_id": geography_id_parser("county"),
    "city_id": geography_id_parser("city"),
    "zip": parse_search_zip,
    "precinct_id": geography_id_parser("precinct"),
    "status": parse_search_status,
}


def check_geography_filters(parsed: dict[str, object], errors: dict[str, str]) -> None:
    for depth, level in enumerate(GEOGRAPHY_LEVELS):
        key = f"{level}_id"
        unit_id = parsed.get(key)
        if not isinstance(unit_id, int):
            continue
        parents = geography_parents(level, unit_id)
        if parents is None:
            errors[key] = f"The selected {level} no longer exists"
            continue
        for parent in reversed(GEOGRAPHY_LEVELS[:depth]):
            parent_key = f"{parent}_id"
            chosen = parsed.get(parent_key)
            if isinstance(chosen, int) and parents[parent_key] != chosen:
                errors[key] = (
                    f"The selected {level} is not in the selected " f"{parent}"
                )
                break


def parse_search(raw: Mapping[str, str | None]) -> SearchRequest:
    request = SearchRequest()
    parsed: dict[str, object] = {}

    for name in SEARCH_FIELDS:
        value = (raw.get(name) or "").strip()
        if not value:
            continue
        request.values[name] = value
        try:
            parsed[name] = _FIELD_RULES[name](value)
        except ValueError as error:
            request.errors[name] = str(error)

    min_age, max_age = parsed.get("min_age"), parsed.get("max_age")
    if isinstance(min_age, int) and isinstance(max_age, int) and min_age > max_age:
        request.errors["max_age"] = "Maximum age must be at least the minimum age"

    check_geography_filters(parsed, request.errors)

    sort = (raw.get("sort") or "").strip()
    direction = (raw.get("dir") or "").strip().lower()
    request.sort = sort if sort in SORT_COLUMNS else DEFAULT_SORT
    request.direction = direction if direction in SORT_DIRECTIONS else DEFAULT_DIRECTION

    page = (raw.get("page") or "").strip()
    if page:
        number = parse_bounded_number(page, MAX_PAGE)
        if number is None or number < 1:
            request.errors["page"] = "Invalid page number"
        else:
            request.page = number

    if request.is_valid:
        request.criteria = VoterSearchCriteria(**parsed)  # type: ignore[arg-type]
    return request
