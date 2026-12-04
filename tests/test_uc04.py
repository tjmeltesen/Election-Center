"""UC04 behavioral contracts using shared SQLAlchemy fixtures."""

from dataclasses import fields
from datetime import date

import pytest

from models.voter_search import (
    geography_parents,
    PAGE_SIZE,
    search_voters,
    SORT_COLUMNS,
    VoterSearchCriteria,
    VoterSummary,
    years_before,
)
from services.security.searchValidation import parse_search
from support.uc04 import (
    _all_names,
    _id,
    _search,
    BULK_VOTERS,
    CORE_VOTERS,
    TODAY,
    TOTAL_VOTERS,
    voter_data,
)


def test_unfiltered_search_returns_every_voter_and_no_staff() -> None:
    result = search_voters(VoterSearchCriteria(), today=TODAY)
    assert result.total == TOTAL_VOTERS
    names = _all_names(VoterSearchCriteria(), "name", "asc")
    assert set(names) == CORE_VOTERS | {f"Bulk Voter {n:03}" for n in range(1, 61)}
    assert "Anderson Admin" not in names
    assert "Pat Anderson" not in names


def test_voter_without_address_or_precinct_still_listed() -> None:
    result = search_voters(VoterSearchCriteria(name="Jack"), today=TODAY)
    assert [(v.name, v.zip, v.precinct, v.status) for v in result.voters] == [
        ("Jack Nobody", None, None, "Pending")
    ]


def test_summary_has_only_the_five_list_columns() -> None:
    """UC04-FR06 and NFR06: no email, phone, DOB or identification in the list."""
    assert [f.name for f in fields(VoterSummary)] == [
        "voter_id",
        "name",
        "zip",
        "precinct",
        "status",
    ]


def test_name_is_a_case_insensitive_partial_match() -> None:
    assert _search(name="anderson") == ["Alice Anderson", "Frank Anderson"]


def test_name_with_apostrophe() -> None:
    assert _search(name="o'neil") == ["Grace O'Neil"]


def test_name_wildcards_are_literal() -> None:
    assert _search(name="_") == ["Ivy Under_score"]
    assert _search(name="%") == []


def test_injection_text_is_just_a_name() -> None:
    """UC04-NFR03: values are parameters, never SQL."""
    assert _search(name="' OR 1=1 --") == []
    assert _search(name='" OR ""="') == []


def test_voter_id_is_exact() -> None:
    assert _search(voter_id=_id("voter", "name", "Dan Davis")) == ["Dan Davis"]


def test_voter_id_of_staff_account_is_not_found() -> None:
    assert _search(voter_id=_id("voter", "name", "Anderson Admin")) == []


def test_min_age_includes_birthday_today() -> None:
    adults = _search(min_age=18, max_age=30)
    assert "Bob Brown" in adults
    assert "Carol Clark" not in adults


def test_max_age_includes_the_whole_final_year() -> None:
    assert _search(max_age=17) == ["Carol Clark"]
    assert _search(min_age=18, max_age=18) == ["Bob Brown"]
    assert _search(min_age=76, max_age=76) == ["Dan Davis"]


def test_age_filter_excludes_voters_without_dob() -> None:
    assert "Jack Nobody" not in _all_names(
        VoterSearchCriteria(min_age=0), "name", "asc"
    )


def test_leap_day_birthday() -> None:
    assert years_before(date(2028, 2, 29), 1) == date(2027, 2, 28)
    assert years_before(date(2028, 2, 29), 4) == date(2024, 2, 29)
    assert _search(min_age=26, max_age=26) == ["Grace O'Neil", "Ivy Under_score"]


def test_state() -> None:
    assert _search(state_id=_id("state", "code", "IL")) == [
        "Erin Evans",
        "Ivy Under_score",
    ]


def test_county() -> None:
    result = search_voters(
        VoterSearchCriteria(county_id=_id("county", "name", "Linn")), today=TODAY
    )
    assert result.total == BULK_VOTERS + 1  # Dan plus the bulk voters


def test_city() -> None:
    assert _search(city_id=_id("city", "name", "Coralville")) == [
        "Carol Clark",
        "Grace O'Neil",
    ]


def test_zip() -> None:
    assert _search(zip="52240") == ["Alice Anderson", "Frank Anderson"]


def test_precinct() -> None:
    assert _search(precinct_id=_id("precinct", "name", "IC-2")) == ["Bob Brown"]


def test_status() -> None:
    assert _search(status="Pending") == ["Carol Clark", "Jack Nobody"]
    assert _search(status="Suspended") == ["Erin Evans"]


def test_criteria_are_combined_with_and() -> None:
    iowa = _id("state", "code", "IA")
    assert _search(name="anderson", state_id=iowa) == [
        "Alice Anderson",
        "Frank Anderson",
    ]
    assert _search(name="anderson", state_id=iowa, status="Approved") == [
        "Alice Anderson"
    ]
    assert _search(name="anderson", state_id=iowa, status="Approved", min_age=40) == []


def test_contradictory_geography_returns_nothing() -> None:
    assert (
        _search(
            state_id=_id("state", "code", "IL"),
            city_id=_id("city", "name", "Iowa City"),
        )
        == []
    )


def test_no_matches_gives_an_empty_page() -> None:
    result = search_voters(VoterSearchCriteria(name="zzz-nobody"), today=TODAY)
    assert (result.total, result.voters, result.page, result.pages) == (0, [], 1, 1)
    assert (result.first, result.last) == (0, 0)


def test_fifty_records_per_page() -> None:
    first = search_voters(VoterSearchCriteria(), today=TODAY)
    second = search_voters(VoterSearchCriteria(), page=2, today=TODAY)
    assert PAGE_SIZE == 50
    assert (len(first.voters), len(second.voters)) == (50, TOTAL_VOTERS - 50)
    assert (first.pages, first.first, first.last) == (2, 1, 50)
    assert (second.first, second.last) == (51, TOTAL_VOTERS)
    assert not {v.voter_id for v in first.voters} & {v.voter_id for v in second.voters}


def test_out_of_range_pages_are_clamped() -> None:
    assert search_voters(VoterSearchCriteria(), page=99, today=TODAY).page == 2
    assert search_voters(VoterSearchCriteria(), page=0, today=TODAY).page == 1


@pytest.mark.parametrize("sort", sorted(SORT_COLUMNS))
@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_sort_covers_all_records_not_just_the_page(sort: str, direction: str) -> None:
    every = search_voters(VoterSearchCriteria(), today=TODAY)
    rows = []
    for page in range(1, every.pages + 1):
        rows.extend(
            search_voters(
                VoterSearchCriteria(),
                page=page,
                sort=sort,
                direction=direction,
                today=TODAY,
            ).voters
        )
    assert len(rows) == TOTAL_VOTERS
    present = [getattr(v, sort) for v in rows if getattr(v, sort) is not None]
    key = (lambda value: value.casefold()) if sort != "voter_id" else None
    assert present == sorted(present, key=key, reverse=direction == "desc")
    # Empty values (Jack has no ZIP or precinct) always come last.
    empties = [i for i, v in enumerate(rows) if getattr(v, sort) is None]
    assert empties == list(range(len(present), len(rows)))


def test_sort_applies_with_filters() -> None:
    names = _all_names(
        VoterSearchCriteria(state_id=_id("state", "code", "IA")), "name", "desc"
    )
    assert names[0] == "Grace O'Neil"
    assert names[-1] == "Alice Anderson"


@pytest.mark.parametrize(
    ("sort", "direction"),
    [("email", "asc"), ("name; DROP TABLE account", "asc"), ("name", "sideways")],
)
def test_unknown_sort_is_rejected(sort: str, direction: str) -> None:
    with pytest.raises(ValueError):
        search_voters(
            VoterSearchCriteria(), sort=sort, direction=direction, today=TODAY
        )


def test_criteria_params_only_include_applied_values() -> None:
    criteria = VoterSearchCriteria(name="Ann", min_age=18, zip="52240")
    assert criteria.is_filtered
    assert criteria.as_params() == {"name": "Ann", "min_age": "18", "zip": "52240"}
    assert not VoterSearchCriteria().is_filtered
    assert VoterSearchCriteria().as_params() == {}


def test_geography_parents() -> None:
    ic1 = _id("precinct", "name", "IC-1")
    parents = geography_parents("precinct", ic1)
    assert parents == {
        "precinct_id": ic1,
        "city_id": _id("city", "name", "Iowa City"),
        "county_id": _id("county", "name", "Johnson"),
        "state_id": _id("state", "code", "IA"),
    }
    assert geography_parents("city", 999_999) is None
    with pytest.raises(ValueError):
        geography_parents("country", 1)


def test_full_matching_geography_is_valid() -> None:
    request = parse_search(
        {
            "state_id": str(_id("state", "code", "IA")),
            "county_id": str(_id("county", "name", "Johnson")),
            "city_id": str(_id("city", "name", "Iowa City")),
            "precinct_id": str(_id("precinct", "name", "IC-2")),
        }
    )
    assert request.is_valid
    names = [v.name for v in search_voters(request.criteria, today=TODAY).voters]
    assert names == ["Bob Brown"]


def test_missing_geography_unit_is_reported() -> None:
    request = parse_search({"state_id": "999999", "city_id": "999998"})
    assert request.errors == {
        "state_id": "The selected state no longer exists",
        "city_id": "The selected city no longer exists",
    }


@pytest.mark.parametrize(
    ("chosen", "field", "message"),
    [
        (
            {"state": "IA", "county": "Cook"},
            "county_id",
            "The selected county is not in the selected state",
        ),
        (
            {"county": "Linn", "city": "Coralville"},
            "city_id",
            "The selected city is not in the selected county",
        ),
        (
            {"city": "Iowa City", "precinct": "CV-1"},
            "precinct_id",
            "The selected precinct is not in the selected city",
        ),
        (  # levels in between left blank
            {"state": "IA", "precinct": "CH-1"},
            "precinct_id",
            "The selected precinct is not in the selected state",
        ),
    ],
)
def test_geography_outside_its_parent_is_reported(
    chosen: dict[str, str], field: str, message: str
) -> None:
    raw = {
        f"{level}_id": str(_id(level, "name" if level != "state" else "code", value))
        for level, value in chosen.items()
    }
    request = parse_search(raw)
    assert request.errors == {field: message}
    assert not request.criteria.is_filtered
