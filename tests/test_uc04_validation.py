import pytest

from models.voter_search import VoterSearchCriteria
from services.security.searchValidation import parse_search


def test_blank_request_is_an_unfiltered_search() -> None:
    request = parse_search({})
    assert request.is_valid
    assert request.criteria == VoterSearchCriteria()
    assert (request.page, request.sort, request.direction) == (1, "name", "asc")
    assert request.values == {}


def test_blank_and_whitespace_fields_are_not_applied() -> None:
    """Clearing a filter submits it empty (UC04-FR10)."""
    request = parse_search({"name": "   ", "zip": "", "status": None})
    assert request.is_valid
    assert not request.criteria.is_filtered


def test_valid_values_become_typed_criteria() -> None:
    request = parse_search(
        {
            "name": "  Ann   Lee ",
            "voter_id": "42",
            "min_age": "18",
            "max_age": "65",
            "zip": "52240",
            "status": "pending",
        }
    )
    assert request.is_valid
    assert request.criteria == VoterSearchCriteria(
        name="Ann Lee",
        voter_id=42,
        min_age=18,
        max_age=65,
        zip="52240",
        status="Pending",
    )
    # The form is re-filled with what was typed (trimmed), not the normalized value.
    assert request.values["name"] == "Ann   Lee"


def test_unknown_parameters_are_ignored() -> None:
    request = parse_search({"email": "x@example.com", "role": "Administrator"})
    assert request.is_valid
    assert not request.criteria.is_filtered


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("name", "x" * 256, "Name must be at most 255 characters"),
        ("voter_id", "0", "Voter ID must be a positive whole number"),
        ("voter_id", "-3", "Voter ID must be a positive whole number"),
        ("voter_id", "1.5", "Voter ID must be a positive whole number"),
        ("voter_id", "abc", "Voter ID must be a positive whole number"),
        ("voter_id", "１２", "Voter ID must be a positive whole number"),
        ("voter_id", "99999999999", "Voter ID must be a positive whole number"),
        ("voter_id", "1 OR 1=1", "Voter ID must be a positive whole number"),
        ("min_age", "131", "Minimum age must be a whole number from 0 to 130"),
        ("min_age", "-1", "Minimum age must be a whole number from 0 to 130"),
        ("max_age", "18.5", "Maximum age must be a whole number from 0 to 130"),
        ("max_age", "eighteen", "Maximum age must be a whole number from 0 to 130"),
        ("zip", "5224", "ZIP code must be exactly five digits"),
        ("zip", "522401", "ZIP code must be exactly five digits"),
        ("zip", "52240-1234", "ZIP code must be exactly five digits"),
        ("zip", "abcde", "ZIP code must be exactly five digits"),
        ("status", "Active", "Select a registration status from the list"),
        ("state_id", "Iowa", "Select a state from the list"),
        ("county_id", "0", "Select a county from the list"),
        ("city_id", "-2", "Select a city from the list"),
        ("precinct_id", "1;DROP", "Select a precinct from the list"),
    ],
)
def test_invalid_field_is_reported(field: str, value: str, message: str) -> None:
    request = parse_search({field: value})
    assert not request.is_valid
    assert request.errors == {field: message}
    assert request.values == {field: value}
    assert request.criteria == VoterSearchCriteria()  # nothing is searched


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "x" * 255),
        ("min_age", "0"),
        ("max_age", "130"),
        ("voter_id", "2147483647"),
        ("status", "SUSPENDED"),
    ],
)
def test_boundary_values_are_accepted(field: str, value: str) -> None:
    assert parse_search({field: value}).is_valid


def test_min_age_above_max_age_is_reported_on_max_age() -> None:
    request = parse_search({"min_age": "40", "max_age": "30"})
    assert request.errors == {"max_age": "Maximum age must be at least the minimum age"}


def test_equal_ages_are_allowed() -> None:
    request = parse_search({"min_age": "30", "max_age": "30"})
    assert request.criteria == VoterSearchCriteria(min_age=30, max_age=30)


def test_all_errors_are_collected_together() -> None:
    request = parse_search(
        {"voter_id": "x", "zip": "1", "status": "nope", "name": "Valid Name"}
    )
    assert set(request.errors) == {"voter_id", "zip", "status"}
    assert request.values["name"] == "Valid Name"


@pytest.mark.parametrize(
    ("sort", "direction", "expected"),
    [
        ("zip", "desc", ("zip", "desc")),
        ("precinct", "DESC", ("precinct", "desc")),
        ("email", "asc", ("name", "asc")),
        ("name; DROP TABLE account", "sideways", ("name", "asc")),
        (None, None, ("name", "asc")),
    ],
)
def test_sort_falls_back_to_default(
    sort: str | None, direction: str | None, expected: tuple[str, str]
) -> None:
    request = parse_search({"sort": sort, "dir": direction})
    assert request.is_valid
    assert (request.sort, request.direction) == expected


def test_page_number() -> None:
    assert parse_search({"page": "3"}).page == 3
    assert parse_search({"page": ""}).page == 1


@pytest.mark.parametrize("page", ["0", "-1", "two", "1.0", "99999999"])
def test_invalid_page_is_reported(page: str) -> None:
    assert parse_search({"page": page}).errors == {"page": "Invalid page number"}
