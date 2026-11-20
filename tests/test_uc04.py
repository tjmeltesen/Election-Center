"""UC04 voter information search checks against one SQL upload."""

import json
import uuid
from dataclasses import fields
from datetime import date
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import urlencode

import pytest

from db import init_db
from db.init_db import split_statements
from models.dbservice import DBService
from models.voter_search import (
    PAGE_SIZE,
    SORT_COLUMNS,
    VoterSearchCriteria,
    VoterSummary,
    geography_parents,
    search_voters,
    years_before,
)
from services.security.searchValidation import parse_search
from services.security.hashing import hash_password, hash_token
from html import unescape

from models import search_audit, voter_search
from models.voter_search import age_on
from services.internal import voterSearchService
from support.http import simulate_request
from support.mysql_server import reset_test_data

PASSWORD_HASH = hash_password("plan-password", bytes.fromhex("44" * 16))
ADMIN_TOKEN = "search-admin"
POLL_TOKEN = "search-poll"
VOTER_TOKEN = "search-voter"
UC04_SQL = Path(__file__).resolve().parent / "support" / "uc04.sql"

TODAY = date(2026, 11, 8)
BULK_VOTERS = 60
CORE_VOTERS = {
    "Alice Anderson",
    "Bob Brown",
    "Carol Clark",
    "Dan Davis",
    "Erin Evans",
    "Frank Anderson",
    "Grace O'Neil",
    "Ivy Under_score",
    "Jack Nobody",
}
TOTAL_VOTERS = len(CORE_VOTERS) + BULK_VOTERS


@pytest.fixture(scope="module", autouse=True)
def test_input(test_schema: None) -> None:
    """Load support/uc04.sql plus bulk voters once for every check in this module."""
    reset_test_data()
    with DBService.transaction() as cursor:
        cursor.execute("SET @password_hash = %s", (PASSWORD_HASH,))
        cursor.execute("SET @admin_token_hash = %s", (hash_token(ADMIN_TOKEN),))
        cursor.execute("SET @poll_token_hash = %s", (hash_token(POLL_TOKEN),))
        cursor.execute("SET @voter_token_hash = %s", (hash_token(VOTER_TOKEN),))
        for statement in split_statements(UC04_SQL.read_text(encoding="utf-8")):
            cursor.execute(statement)
        for number in range(1, BULK_VOTERS + 1):
            cursor.execute(
                "INSERT INTO account (role_id, precinct_id, account_status) "
                "SELECT role_id, @cr1, 'Approved' FROM role WHERE role_name = 'Voter'"
            )
            cursor.execute(
                "INSERT INTO user_record "
                "(user_id, email, carrier, password_hash, name, dob) "
                "VALUES (LAST_INSERT_ID(), %s, 'Other', @password_hash, %s, %s)",
                (
                    f"bulk{number:03}@example.com",
                    f"Bulk Voter {number:03}",
                    "1980-06-15",
                ),
            )
            cursor.execute(
                "INSERT INTO address (user_id, city_id, street, zip) "
                "VALUES (LAST_INSERT_ID(), @cedar_rapids, %s, '52402')",
                (f"{number} Bulk Ave",),
            )


def _id(table: str, column: str, value: str) -> int:
    """Look up a seeded row's id by its unique name (fixed table names only)."""
    queries = {
        "state": "SELECT state_id AS id FROM state WHERE state_code = %s",
        "county": "SELECT county_id AS id FROM county WHERE county_name = %s",
        "city": "SELECT city_id AS id FROM city WHERE city_name = %s",
        "precinct": "SELECT precinct_id AS id FROM precinct WHERE precinct_name = %s",
        "voter": "SELECT user_id AS id FROM user_record WHERE name = %s",
    }
    row = DBService.get_row(queries[table], (value,))
    assert row is not None, f"{table} {column}={value} not seeded"
    return int(row["id"])


def _search(**criteria: Any) -> list[str]:
    """Names on the first page, for criteria that match fewer than one page."""
    result = search_voters(VoterSearchCriteria(**criteria), today=TODAY)
    assert result.total == len(result.voters), "use _all_names for multi-page results"
    return [voter.name for voter in result.voters]


def _all_names(criteria: VoterSearchCriteria, sort: str, direction: str) -> list[str]:
    first = search_voters(criteria, sort=sort, direction=direction, today=TODAY)
    names = [voter.name for voter in first.voters]
    for page in range(2, first.pages + 1):
        result = search_voters(
            criteria, page=page, sort=sort, direction=direction, today=TODAY
        )
        names.extend(voter.name for voter in result.voters)
    return names


# --- Who is searchable ---------------------------------------------------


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


# --- Individual criteria (UC04-FR02) -------------------------------------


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


# --- Combined criteria (UC04-FR03) and no matches (FR08) ------------------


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


# --- Pagination and sorting (UC04-FR06, FR07) -----------------------------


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


# --- Criteria helpers -----------------------------------------------------


def test_criteria_params_only_include_applied_values() -> None:
    criteria = VoterSearchCriteria(name="Ann", min_age=18, zip="52240")
    assert criteria.is_filtered
    assert criteria.as_params() == {"name": "Ann", "min_age": "18", "zip": "52240"}
    assert not VoterSearchCriteria().is_filtered
    assert VoterSearchCriteria().as_params() == {}


# --- Geography validation against seeded units (UC04-FR05) ----------------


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


# --- Search page over HTTP (UC04-FR01, FR05, FR06, FR08, FR10, FR11) -------


def _page(
    query: dict[str, str] | None = None, token: str | None = ADMIN_TOKEN
) -> tuple[int, str]:
    path = f"/voters?{urlencode(query)}" if query else "/voters"
    status, _, body = simulate_request(
        "GET", path, cookie=f"session_token={token}" if token else None
    )
    return status, body.decode("utf-8")


def _result_rows(body: str) -> int:
    tbody = body.split('<tbody id="voters">', 1)
    return tbody[1].split("</tbody>", 1)[0].count("<tr>") if len(tbody) == 2 else 0


def test_signed_out_user_is_rejected() -> None:
    status, body = _page(token=None)
    assert status == 401
    assert "Alice Anderson" not in body


def test_voter_is_forbidden() -> None:
    status, body = _page(token=VOTER_TOKEN)
    assert status == 403
    assert "Alice Anderson" not in body


@pytest.mark.parametrize("token", [ADMIN_TOKEN, POLL_TOKEN])
def test_admin_and_poll_manager_can_search(token: str) -> None:
    status, body = _page({"name": "anderson"}, token)
    assert status == 200
    assert _result_rows(body) == 2
    assert "Showing 1–2 of 2 voters" in body
    # The navigation tab is shown and marked as the current page.
    assert 'aria-current="page">Voter Search</a>' in body


def test_voter_navigation_has_no_search_tab() -> None:
    _, _, body = simulate_request("GET", "/home", cookie=f"session_token={VOTER_TOKEN}")
    assert b'href="/voters"' not in body


@pytest.mark.parametrize("method", ["POST"])
def test_search_page_cannot_change_data(method: str) -> None:
    """UC04-FR11: there is no write route on the search page."""
    status, _, _ = simulate_request(
        method, "/voters", {"name": "x"}, cookie=f"session_token={ADMIN_TOKEN}"
    )
    assert status == 404


def test_page_shows_unfiltered_first_page() -> None:
    status, body = _page()
    assert status == 200
    assert _result_rows(body) == 50
    assert f"Showing 1–50 of {TOTAL_VOTERS} voters" in body
    assert 'id="next-page" href="/voters?page=2"' in body
    assert 'id="active-filters"' not in body


def test_second_page_links_back() -> None:
    _, body = _page({"page": "2"})
    assert _result_rows(body) == TOTAL_VOTERS - 50
    assert 'id="previous-page" href="/voters"' in body
    assert 'id="next-page"' not in body


def test_results_show_only_list_columns() -> None:
    """UC04-FR06 and NFR06."""
    _, body = _page({"name": "alice"})
    for header in ["Voter ID", "Name", "ZIP code", "Precinct", "Registration status"]:
        assert f">{header}<" in body
    assert "52240" in body and "IC-1" in body
    for secret in ["alice@example.com", "3195550101", "1990-05-01", "VERIZON"]:
        assert secret not in body


def test_dropdowns_list_seeded_geography() -> None:
    _, body = _page()
    assert '<optgroup label="Iowa">' in body
    assert '<optgroup label="Johnson County, IA">' in body
    assert '<optgroup label="Iowa City, IA">' in body
    for unit in ["Illinois", "Linn", "Coralville", "CH-1"]:
        assert f">{unit}</option>" in body


def test_selected_values_are_kept_in_the_form() -> None:
    johnson = str(_id("county", "name", "Johnson"))
    _, body = _page({"county_id": johnson, "status": "approved", "zip": "52240"})
    assert f'<option value="{johnson}"  selected>Johnson</option>' in body
    assert '<option value="Approved"  selected>Approved</option>' in body
    assert 'value="52240"' in body


def test_no_results_message() -> None:
    """UC04-FR08, A1."""
    status, body = _page({"name": "zzz-nobody"})
    assert status == 200
    assert "No results found" in body
    assert '<tbody id="voters">' not in body


def test_invalid_criteria_show_errors_and_keep_input() -> None:
    """UC04-FR05, A2."""
    status, body = _page({"zip": "5224", "min_age": "abc", "name": "Kept"})
    assert status == 400
    assert 'id="search-errors"' in body
    assert "ZIP code must be exactly five digits" in body
    assert "Minimum age must be a whole number from 0 to 130" in body
    assert body.count('aria-invalid="true"') == 2
    assert 'value="5224"' in body and 'value="Kept"' in body
    assert '<tbody id="voters">' not in body


def test_geography_mismatch_is_shown_as_an_error() -> None:
    status, body = _page(
        {
            "state_id": str(_id("state", "code", "IL")),
            "city_id": str(_id("city", "name", "Iowa City")),
        }
    )
    assert status == 400
    assert "The selected city is not in the selected state" in body


def test_active_filters_can_be_removed_one_at_a_time() -> None:
    """UC04-FR10: each chip links to the same search without that criterion."""
    iowa = str(_id("state", "code", "IA"))
    _, body = _page({"name": "anderson", "state_id": iowa, "sort": "zip"})
    assert 'id="active-filters"' in body
    assert "Name: anderson" in body
    assert "State: Iowa" in body
    assert f'href="/voters?state_id={iowa}&amp;sort=zip"' in body  # remove name
    assert 'href="/voters?name=anderson&amp;sort=zip"' in body  # remove state
    assert 'id="clear-filters" href="/voters"' in body


def test_sort_headers_toggle_and_keep_criteria() -> None:
    _, body = _page({"name": "anderson"})
    assert '<th scope="col" aria-sort="ascending">' in body
    assert 'href="/voters?name=anderson&amp;dir=desc">Name' in body
    assert 'href="/voters?name=anderson&amp;sort=zip">ZIP code' in body


def test_resubmitting_the_form_keeps_the_sort() -> None:
    _, body = _page({"sort": "zip", "dir": "desc"})
    assert '<input type="hidden" name="sort" value="zip" />' in body
    assert '<input type="hidden" name="dir" value="desc" />' in body
    assert "sorted by ZIP code (descending)" in body


def test_unknown_sort_falls_back_quietly() -> None:
    status, body = _page({"sort": "email"})
    assert status == 200
    assert "sorted by Name (ascending)" in body


def test_profile_links_carry_the_search_back() -> None:
    alice = _id("voter", "name", "Alice Anderson")
    _, body = _page({"name": "alice"})
    assert f'href="/voters/profile?name=alice&amp;user_id={alice}"' in body


def test_user_input_is_escaped() -> None:
    status, body = _page({"name": '<script>alert("x")</script>'})
    assert status == 200
    assert "<script>" not in body
    assert "&lt;script&gt;" in body


def test_injection_text_over_http_matches_nothing() -> None:
    """UC04-NFR03."""
    status, body = _page({"name": "' OR 1=1 --", "voter_id": "1 OR 1=1"})
    assert status == 400  # voter_id is not a number
    status, body = _page({"name": "' OR 1=1 --"})
    assert status == 200
    assert "No results found" in body


def test_database_failure_offers_retry() -> None:
    with mock.patch.object(
        voterSearchService, "search", side_effect=RuntimeError("db down")
    ):
        status, body = _page({"name": "anderson"})
    assert status == 503
    assert "Unable to search voters right now." in body
    assert 'id="retry-search" href="/voters?name=anderson"' in body


# --- Voter profile (UC04-FR09, FR11) --------------------------------------


def _profile(
    user_id: int | str, token: str | None = ADMIN_TOKEN, **search: str
) -> tuple[int, str]:
    query = urlencode({"user_id": user_id, **search})
    status, _, body = simulate_request(
        "GET",
        f"/voters/profile?{query}",
        cookie=f"session_token={token}" if token else None,
    )
    return status, body.decode("utf-8")


def _fields(body: str) -> dict[str, str]:
    """dt/dd pairs from the profile, unescaped."""
    section = body.split('<dl id="voter-profile">', 1)[1].split("</dl>", 1)[0]
    labels = [part.split("</dt>", 1)[0] for part in section.split("<dt>")[1:]]
    values = [part.split("</dd>", 1)[0] for part in section.split("<dd>")[1:]]
    return {unescape(k): unescape(v) for k, v in zip(labels, values)}


def test_administrator_sees_the_full_profile() -> None:
    alice = _id("voter", "name", "Alice Anderson")
    status, body = _profile(alice)
    assert status == 200
    fields = _fields(body)
    assert list(fields) == [
        "Voter ID",
        "Name",
        "Date of birth",
        "Age",
        "Primary residential address",
        "County",
        "Precinct",
        "Registration status",
        "Email address",
        "Phone number",
        "Phone carrier",
    ]
    assert fields["Voter ID"] == str(alice)
    assert fields["Date of birth"] == "1990-05-01"
    assert fields["Primary residential address"] == "10 Clinton St\nIowa City, IA 52240"
    assert fields["County"] == "Johnson"
    assert fields["Precinct"] == "IC-1"
    assert fields["Email address"] == "alice@example.com"
    assert fields["Phone number"] == "(319) 555-0101"
    assert fields["Phone carrier"] == "VERIZON"
    assert 'id="role-note"' not in body


def test_poll_manager_sees_a_limited_profile() -> None:
    status, body = _profile(_id("voter", "name", "Alice Anderson"), POLL_TOKEN)
    assert status == 200
    fields = _fields(body)
    assert list(fields) == [
        "Voter ID",
        "Name",
        "Age",
        "Primary residential address",
        "County",
        "Precinct",
        "Registration status",
    ]
    for hidden in [
        "alice@example.com",
        "3195550101",
        "555-0101",
        "VERIZON",
        "1990-05-01",
    ]:
        assert hidden not in body
    assert 'id="role-note"' in body


def test_identification_documents_never_appear() -> None:
    """UC04-NFR06: neither role sees identification from search."""
    for token in (ADMIN_TOKEN, POLL_TOKEN):
        _, body = _profile(_id("voter", "name", "Alice Anderson"), token)
        assert "identification" not in body.lower()
        assert "document" not in body.lower()


def test_age_is_shown_as_of_today() -> None:
    assert age_on(date(1990, 5, 1), TODAY) == 36
    assert age_on(date(2008, 11, 8), TODAY) == 18  # birthday today
    assert age_on(date(2008, 11, 9), TODAY) == 17  # birthday tomorrow
    assert age_on(date(2000, 2, 29), date(2026, 2, 28)) == 25
    assert age_on(date(2000, 2, 29), date(2026, 3, 1)) == 26


def test_missing_details_say_not_provided() -> None:
    _, body = _profile(_id("voter", "name", "Jack Nobody"))
    fields = _fields(body)
    for label in [
        "Date of birth",
        "Age",
        "Primary residential address",
        "Precinct",
        "Phone number",
    ]:
        assert fields[label] == "Not provided"


def test_profile_requires_admin_or_poll_manager() -> None:
    alice = _id("voter", "name", "Alice Anderson")
    assert _profile(alice, token=None)[0] == 401
    status, body = _profile(alice, VOTER_TOKEN)
    assert status == 403
    assert "alice@example.com" not in body


def test_service_refuses_other_roles() -> None:
    with pytest.raises(PermissionError):
        voterSearchService.profile_for_role(1, "Voter")
    admin, poll = (
        set(voterSearchService.PROFILE_FIELDS[r])
        for r in ("Administrator", "Poll Manager")
    )
    assert poll < admin
    assert not poll & {"dob", "email", "phone", "carrier"}


@pytest.mark.parametrize("user_id", ["", "abc", "-1", "0", "1.5", "99999999999"])
def test_invalid_voter_id_is_rejected(user_id: str) -> None:
    status, body = _profile(user_id)
    assert status == 400
    assert "Invalid voter ID" in body
    assert '<dl id="voter-profile">' not in body


def test_unknown_or_staff_account_is_not_found() -> None:
    for user_id in (999_999, _id("voter", "name", "Anderson Admin")):
        status, body = _profile(user_id)
        assert status == 404
        assert "Voter not found" in body
        assert "search-admin@example.com" not in body


def test_back_link_restores_the_search() -> None:
    _, body = _profile(
        _id("voter", "name", "Alice Anderson"),
        name="anderson",
        sort="zip",
        page="1",
        email="ignored@example.com",
    )
    assert (
        'id="back-to-results" href="/voters?name=anderson&amp;sort=zip&amp;page=1"'
        in body
    )


def test_view_link_from_results_opens_the_profile() -> None:
    _, results = _page({"name": "alice"})
    href = unescape(
        results.split('aria-label="View profile of voter', 1)[0]
        .rsplit('href="', 1)[1]
        .split('"', 1)[0]
    )
    status, _, body = simulate_request(
        "GET", href, cookie=f"session_token={ADMIN_TOKEN}"
    )
    assert status == 200
    assert "Alice Anderson" in body.decode("utf-8")


def test_profile_page_has_no_way_to_edit() -> None:
    """UC04-FR11."""
    alice = _id("voter", "name", "Alice Anderson")
    _, body = _profile(alice)
    assert "<form" not in body
    status, _, _ = simulate_request(
        "POST",
        "/voters/profile",
        {"user_id": alice},
        cookie=f"session_token={ADMIN_TOKEN}",
    )
    assert status == 404


def test_profile_database_failure_offers_retry() -> None:
    alice = _id("voter", "name", "Alice Anderson")
    with mock.patch.object(
        voterSearchService, "get_voter_profile", side_effect=RuntimeError
    ):
        status, body = _profile(alice, name="alice")
    assert status == 503
    assert "Unable to load this voter right now." in body
    assert (
        f'id="retry-profile" href="/voters/profile?user_id={alice}&amp;name=alice"'
        in body
    )


# --- Search audit log (UC04-NFR05) ----------------------------------------


def _audit(token: str = ADMIN_TOKEN) -> list[dict[str, Any]]:
    actor = "Anderson Admin" if token == ADMIN_TOKEN else "Pat Anderson"
    return DBService.get_rows(
        "SELECT actor_user_id, affected_user_id, action, result_count, "
        "redacted_change_summary AS summary, occurred_at, "
        "TIMESTAMPDIFF(SECOND, occurred_at, UTC_TIMESTAMP()) AS age_seconds "
        "FROM audit_event WHERE actor_user_id = %s ORDER BY audit_id",
        (_id("voter", "name", actor),),
    )


def _fresh_start(token: str = ADMIN_TOKEN) -> int:
    """Run a uniquely-named search so the next one can't count as a repeat."""
    _page({"name": f"reset-{uuid.uuid4().hex}"}, token)
    return len(_audit(token))


def test_a_search_is_recorded_with_actor_criteria_count_and_time() -> None:
    before = _fresh_start()
    iowa = str(_id("state", "code", "IA"))
    status, _ = _page({"name": "anderson", "state_id": iowa, "zip": "52240"})
    assert status == 200
    rows = _audit()
    assert len(rows) == before + 1
    row = rows[-1]
    assert row["actor_user_id"] == _id("voter", "name", "Anderson Admin")
    assert row["affected_user_id"] is None
    assert row["action"] == "voter_search"
    assert row["result_count"] == 2
    assert json.loads(row["summary"]) == {
        "name": "anderson",
        "state_id": iowa,
        "zip": "52240",
    }
    assert 0 <= row["age_seconds"] < 60  # stored in UTC


def test_poll_manager_searches_are_recorded_too() -> None:
    before = _fresh_start(POLL_TOKEN)
    _page({"status": "Pending"}, POLL_TOKEN)
    rows = _audit(POLL_TOKEN)
    assert len(rows) == before + 1
    assert (rows[-1]["result_count"], rows[-1]["summary"]) == (
        2,
        '{"status":"Pending"}',
    )


def test_paging_and_sorting_are_not_new_searches() -> None:
    before = _fresh_start()
    _page({"status": "Approved"})
    _page({"status": "Approved", "page": "2"})
    _page({"status": "Approved", "sort": "zip", "dir": "desc"})
    _page({"status": "Approved", "sort": "zip", "dir": "desc", "page": "2"})
    assert len(_audit()) == before + 1


def test_returning_from_a_profile_is_not_a_new_search() -> None:
    before = _fresh_start()
    _, body = _page({"name": "alice"})
    profile = unescape(
        body.split('aria-label="View profile of voter', 1)[0]
        .rsplit('href="', 1)[1]
        .split('"', 1)[0]
    )
    _, _, profile_body = simulate_request(
        "GET", profile, cookie=f"session_token={ADMIN_TOKEN}"
    )
    back = unescape(
        profile_body.decode()
        .split('id="back-to-results" href="', 1)[1]
        .split('"', 1)[0]
    )
    status, _, _ = simulate_request("GET", back, cookie=f"session_token={ADMIN_TOKEN}")
    assert status == 200
    assert len(_audit()) == before + 1


def test_changing_criteria_is_a_new_search() -> None:
    """Including removing one filter chip (UC04-FR10)."""
    before = _fresh_start()
    _page({"name": "anderson", "zip": "52240"})
    _page({"zip": "52240"})
    _page({"zip": "52240", "status": "Approved"})
    rows = _audit()
    assert len(rows) == before + 3
    assert [r["result_count"] for r in rows[-3:]] == [2, 2, 1]


def test_rerunning_an_earlier_search_after_another_is_recorded() -> None:
    before = _fresh_start()
    _page({"name": "dan"})
    _page({"name": "erin"})
    _page({"name": "dan"})
    assert len(_audit()) == before + 3


def test_same_search_after_the_window_is_recorded_again() -> None:
    before = _fresh_start(POLL_TOKEN)
    poll = _id("voter", "name", "Pat Anderson")
    DBService.execute(  # an identical search from long ago
        "INSERT INTO audit_event (actor_user_id, action, occurred_at, "
        "result_count, redacted_change_summary) "
        "VALUES (%s, 'voter_search', UTC_TIMESTAMP() - INTERVAL %s MINUTE, 1, %s)",
        (poll, search_audit.SEARCH_REPEAT_WINDOW_MINUTES + 1, '{"name":"bob"}'),
    )
    _page({"name": "bob"}, POLL_TOKEN)
    assert len(_audit(POLL_TOKEN)) == before + 2


def test_each_user_has_their_own_history() -> None:
    _fresh_start()
    poll_before = _fresh_start(POLL_TOKEN)
    _page({"name": "grace"})
    _page({"name": "grace"}, POLL_TOKEN)
    assert len(_audit(POLL_TOKEN)) == poll_before + 1


def test_unfiltered_and_empty_searches_are_recorded() -> None:
    before = _fresh_start()
    _page()
    _page({"name": "zzz-nobody"})
    rows = _audit()
    assert len(rows) == before + 2
    assert (rows[-2]["summary"], rows[-2]["result_count"]) == ("{}", TOTAL_VOTERS)
    assert rows[-1]["result_count"] == 0


def test_invalid_searches_are_not_recorded() -> None:
    before = _fresh_start()
    status, _ = _page({"zip": "1"})
    assert status == 400
    assert len(_audit()) == before


def test_opening_a_profile_is_not_recorded_as_a_search() -> None:
    before = _fresh_start()
    _profile(_id("voter", "name", "Alice Anderson"))
    assert len(_audit()) == before


def test_no_results_are_shown_if_the_search_cannot_be_recorded() -> None:
    _fresh_start()
    with mock.patch.object(
        voterSearchService, "record_search", side_effect=RuntimeError("audit down")
    ):
        status, body = _page({"name": "alice"})
    assert status == 503
    assert "Alice Anderson" not in body.split('id="voter-results"', 1)[1]


def test_record_search_rejects_bad_values() -> None:
    with pytest.raises(ValueError):
        search_audit.record_search(0, "{}", 1)
    with pytest.raises(ValueError):
        search_audit.record_search(1, "{}", -1)


def test_summary_is_stable_and_excludes_page_and_sort() -> None:
    a = search_audit.criteria_summary({"zip": "52240", "name": "x"})
    b = search_audit.criteria_summary({"name": "x", "zip": "52240"})
    assert a == b == '{"name":"x","zip":"52240"}'


# --- Performance support (UC04-NFR04) -------------------------------------


def _search_indexes() -> set[tuple[str, str]]:
    rows = DBService.get_rows(
        "SELECT DISTINCT TABLE_NAME AS t, INDEX_NAME AS i "
        "FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE()"
    )
    return {(row["t"], row["i"]) for row in rows}


def test_schema_creates_the_search_indexes() -> None:
    expected = {(table, name) for table, name, _ in init_db.SEARCH_INDEXES}
    assert expected <= _search_indexes()


def test_migration_restores_a_missing_index_and_is_repeatable() -> None:
    DBService.execute("DROP INDEX ix_address_zip ON address")
    assert ("address", "ix_address_zip") not in _search_indexes()
    for _ in range(2):  # the second run must be a no-op, not an error
        with DBService.transaction() as cursor:
            init_db.update_search_indexes(cursor)
    assert ("address", "ix_address_zip") in _search_indexes()


def test_searches_only_join_what_they_need() -> None:
    _, _, joins = voter_search._search_filter(VoterSearchCriteria(name="x"), TODAY)
    assert joins == set()
    _, _, joins = voter_search._search_filter(
        VoterSearchCriteria(state_id=1, zip="52240"), TODAY
    )
    assert "LEFT JOIN county" in voter_search._from(joins)
    assert "LEFT JOIN precinct" not in voter_search._from(joins)
    with pytest.raises(ValueError):
        voter_search._from({"st; DROP TABLE account"})


@pytest.mark.parametrize("sort", sorted(SORT_COLUMNS))
def test_empty_last_guard_only_on_columns_that_can_be_empty(sort: str) -> None:
    order, _ = voter_search._order_clause(sort, "asc")
    assert ("IS NULL" in order) == (sort in {"zip", "precinct"})


def test_every_filter_and_sort_together_still_runs() -> None:
    criteria = VoterSearchCriteria(
        name="a",
        min_age=0,
        max_age=130,
        state_id=_id("state", "code", "IA"),
        county_id=_id("county", "name", "Johnson"),
        city_id=_id("city", "name", "Iowa City"),
        zip="52240",
        precinct_id=_id("precinct", "name", "IC-1"),
        status="Approved",
    )
    for sort in SORT_COLUMNS:
        result = search_voters(criteria, sort=sort, direction="desc", today=TODAY)
        assert [v.name for v in result.voters] == ["Alice Anderson"]
