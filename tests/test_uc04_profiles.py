"""UC04 behavioral contracts using shared SQLAlchemy fixtures."""

from datetime import date
from unittest import mock

import pytest

from models.voter_search import age_on
from services.internal import voterSearchService
from support.http import page_data, simulate_request
from support.uc04 import (
    _fields,
    _id,
    _profile,
    ADMIN_TOKEN,
    POLL_TOKEN,
    TODAY,
    voter_data,
    VOTER_TOKEN,
)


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
    assert page_data(body)["role"] == "Administrator"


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
    assert page_data(body)["role"] == "Poll Manager"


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
    assert page_data(body)["fields"] is None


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
    assert page_data(body)["back_url"] == "/voters?name=anderson&sort=zip&page=1"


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
    assert page_data(body)["retry_url"] == f"/voters/profile?user_id={alice}&name=alice"
