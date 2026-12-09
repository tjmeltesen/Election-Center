"""UC04 behavioral contracts using shared SQLAlchemy fixtures."""

from unittest import mock

import pytest

from services.internal import voterSearchService
from support.http import page_data, simulate_request
from support.uc04 import (
    _id,
    _page,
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
    assert "result" not in page_data(body)


@pytest.mark.parametrize("token", [ADMIN_TOKEN, POLL_TOKEN])
def test_admin_and_poll_manager_can_search(token: str) -> None:
    status, body = _page({"name": "anderson"}, token)
    assert status == 200
    result = page_data(body)["result"]
    assert len(result["voters"]) == result["total"] == 2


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
    data = page_data(body)
    result = data["result"]
    assert result["page"] == 1
    assert len(result["voters"]) == result["page_size"] == 50
    assert result["total"] == TOTAL_VOTERS
    assert not data["request"]["values"]


def test_search_returns_remaining_voters_on_second_page() -> None:
    status, body = _page({"page": "2"})
    assert status == 200
    result = page_data(body)["result"]
    assert result["page"] == 2
    assert len(result["voters"]) == TOTAL_VOTERS - 50


def test_results_show_only_list_columns() -> None:
    _, body = _page({"name": "alice"})
    (row,) = page_data(body)["result"]["voters"]
    assert row == {
        "voter_id": _id("voter", "name", "Alice Anderson"),
        "name": "Alice Anderson",
        "zip": "52240",
        "precinct": "IC-1",
        "status": "Approved",
    }


def test_dropdowns_list_seeded_geography() -> None:
    _, body = _page()
    options = page_data(body)["options"]
    for level, label, group in (
        ("states", "Illinois", ""),
        ("counties", "Linn", "Iowa"),
        ("cities", "Coralville", "Johnson County, IA"),
        ("precincts", "CH-1", "Chicago, IL"),
    ):
        assert (label, group) in {
            (row["label"], row["group"]) for row in options[level]
        }


def test_selected_values_are_kept_in_the_form() -> None:
    johnson = str(_id("county", "name", "Johnson"))
    _, body = _page({"county_id": johnson, "status": "approved", "zip": "52240"})
    request = page_data(body)["request"]
    assert request["criteria"]["county_id"] == int(johnson)
    assert request["criteria"]["status"] == "Approved"
    assert request["values"]["zip"] == "52240"


def test_unmatched_search_returns_an_empty_result() -> None:
    status, body = _page({"name": "zzz-nobody"})
    assert status == 200
    result = page_data(body)["result"]
    assert result["total"] == 0 and result["voters"] == []


def test_invalid_criteria_show_errors_and_keep_input() -> None:
    status, body = _page({"zip": "5224", "min_age": "abc", "name": "Kept"})
    assert status == 400
    data = page_data(body)
    request = data["request"]
    assert "ZIP code must be exactly five digits" in request["errors"]["zip"]
    assert (
        "Minimum age must be a whole number from 0 to 130"
        in request["errors"]["min_age"]
    )
    assert request["values"]["zip"] == "5224"
    assert request["values"]["name"] == "Kept"
    assert data["result"] is None


def test_geography_mismatch_is_shown_as_an_error() -> None:
    status, body = _page(
        {
            "state_id": str(_id("state", "code", "IL")),
            "city_id": str(_id("city", "name", "Iowa City")),
        }
    )
    assert status == 400
    assert "The selected city is not in the selected state" in body


def test_sort_order_is_applied_and_returned() -> None:
    _, body = _page({"sort": "zip", "dir": "desc"})
    data = page_data(body)
    for state in (data["request"], data["result"]):
        assert (state["sort"], state["direction"]) == ("zip", "desc")
    zips = [row["zip"] for row in data["result"]["voters"] if row["zip"]]
    assert len(set(zips)) > 1
    assert zips == sorted(zips, reverse=True)


def test_unknown_sort_falls_back_quietly() -> None:
    status, body = _page({"sort": "email"})
    assert status == 200
    result = page_data(body)["result"]
    assert (result["sort"], result["direction"]) == ("name", "asc")


def test_user_input_is_escaped() -> None:
    status, body = _page({"name": '<script>alert("x")</script>'})
    assert status == 200
    assert "<script>" not in body
    assert page_data(body)["request"]["values"]["name"] == '<script>alert("x")</script>'


def test_injection_text_over_http_matches_nothing() -> None:
    """UC04-NFR03."""
    status, body = _page({"name": "' OR 1=1 --", "voter_id": "1 OR 1=1"})
    assert status == 400  # voter_id is not a number
    status, body = _page({"name": "' OR 1=1 --"})
    assert status == 200
    assert page_data(body)["result"]["voters"] == []


def test_database_failure_offers_retry() -> None:
    with mock.patch.object(
        voterSearchService, "search", side_effect=RuntimeError("db down")
    ):
        status, body = _page({"name": "anderson"})
    assert status == 503
    assert "Unable to search voters right now." in body
    assert page_data(body)["retry_url"] == "/voters?name=anderson"
