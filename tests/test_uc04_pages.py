"""UC04 behavioral contracts using shared SQLAlchemy fixtures."""

from unittest import mock

import pytest

from services.internal import voterSearchService
from support.http import page_data, simulate_request
from support.uc04 import (
    _id,
    _page,
    _result_rows,
    ADMIN_TOKEN,
    POLL_TOKEN,
    TOTAL_VOTERS,
    voter_data,
    VOTER_TOKEN,
)


def test_signed_out_user_is_rejected() -> None:
    status, body = _page(token=None)
    assert status == 401
    assert "Alice Anderson" not in body


def test_voter_is_forbidden() -> None:
    status, body = _page(token=VOTER_TOKEN)
    assert status == 403
    # The signed-in voter (Alice Anderson) sees only her own name in the
    # account menu; no search results are included.
    data = page_data(body)
    assert data["account_name"] == "Alice Anderson"
    assert "result" not in data and body.count("Alice Anderson") == 1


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
