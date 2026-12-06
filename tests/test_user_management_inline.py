from http import HTTPStatus
from unittest import mock
from urllib.parse import urlencode

import pytest

from models.precincts import assign_manager
from models.users.account import Account
from services.external import GmailService
from support.http import page_data
from support.s3 import World, get, post, precinct_of, world

__all__ = ["world"]

RETURN_TO = urlencode({"q": "manager", "role": "Poll Manager", "page": "1"})


def test_list_offers_inline_menus_and_precinct_assignment(world: World) -> None:
    status, body = get("/users", world.admin)
    assert status == HTTPStatus.OK
    data = page_data(body)
    assert data["role_csrf_token"] and data["status_csrf_token"]
    assert data["precinct_csrf_token"]
    assert "North (Iowa City)" in body and "South (Iowa City)" in body


def test_precinct_menu_assigns_moves_and_removes_a_poll_manager(world: World) -> None:
    manager = world.manager.user_id
    for precinct, notice, expected in (
        ("1", "assigned", 1),
        ("2", "assigned", 2),
        ("2", "unchanged", 2),
        ("", "unassigned", None),
        ("", "unchanged", None),
    ):
        status, headers, body = post(
            "/users/account/precinct",
            world.admin,
            "/users/account/precinct",
            user_id=str(manager),
            precinct_id=precinct,
            return_to=RETURN_TO,
        )
        assert status == HTTPStatus.SEE_OTHER, body
        assert headers["Location"].startswith("/users?")
        assert f"notice={notice}" in headers["Location"]
        assert "role=Poll+Manager" in headers["Location"]
        assert precinct_of(manager) == expected


def test_precinct_menu_rejects_voters_and_bad_precincts(world: World) -> None:
    for user_id, precinct_id in (
        (world.voter.user_id, "1"),
        (world.manager.user_id, "999"),
        (world.manager.user_id, "abc"),
    ):
        status, _, body = post(
            "/users/account/precinct",
            world.admin,
            "/users/account/precinct",
            user_id=str(user_id),
            precinct_id=precinct_id,
            return_to=RETURN_TO,
        )
        assert status in {HTTPStatus.BAD_REQUEST, HTTPStatus.NOT_FOUND}, body
        assert "User accounts" in body
    assert precinct_of(world.manager.user_id) is None
    assert precinct_of(world.voter.user_id) is None


def test_poll_manager_manages_accounts_but_sees_precincts_read_only(
    world: World,
) -> None:
    status, body = get("/users", world.manager)
    assert status == HTTPStatus.OK
    assert "other-manager@example.test" in body
    data = page_data(body)
    assert data["role"] == "Poll Manager"
    assert data["role_csrf_token"] and data["status_csrf_token"]
    assert not data["precinct_csrf_token"]
    assert (
        get(f"/users/account?user_id={world.voter.user_id}", world.manager)[0]
        == HTTPStatus.OK
    )
    assert get("/users/create", world.manager)[0] == HTTPStatus.OK


def test_poll_manager_changes_status_inline_but_not_precincts(world: World) -> None:
    with mock.patch.object(GmailService, "send_email"):
        status, headers, body = post(
            "/users/account/status",
            world.manager,
            "/users/account/status",
            user_id=str(world.voter.user_id),
            account_status="Suspended",
            return_to=RETURN_TO,
        )
    assert status == HTTPStatus.SEE_OTHER, body
    assert "notice=saved" in headers["Location"]
    account = Account.get_by_id(world.other_manager.user_id)
    assert account is not None
    with pytest.raises(PermissionError):
        account.update(session_token=world.manager.token, precinct_id=1)
    assert precinct_of(world.other_manager.user_id) is None


def test_poll_manager_sees_assigned_precinct_as_text(world: World) -> None:
    assign_manager(1, world.other_manager.user_id, actor_user_id=world.admin.user_id)
    status, body = get("/users?role=Poll+Manager", world.manager)
    assert status == HTTPStatus.OK
    data = page_data(body)
    assert not data["precinct_csrf_token"]
    assigned = {
        account["user_id"]: account["precinct_id"]
        for account in data["result"]["accounts"]
    }
    assert assigned[world.other_manager.user_id] == 1
    assert dict(data["result"]["precincts"])[1] == "North (Iowa City)"


def test_precinct_menu_requires_administrator_and_csrf(world: World) -> None:
    fields = {"user_id": str(world.manager.user_id), "precinct_id": "1"}
    status, _, _ = post(
        "/users/account/precinct", world.manager, "/users/account/precinct", **fields
    )
    assert status == HTTPStatus.FORBIDDEN
    status, _, _ = post(
        "/users/account/precinct",
        world.admin,
        "/users/account/precinct",
        csrf_token="forged",
        **fields,
    )
    assert status == HTTPStatus.FORBIDDEN
    assert precinct_of(world.manager.user_id) is None


def test_role_menu_redirects_back_to_the_filtered_list(world: World) -> None:
    with mock.patch.object(GmailService, "send_email"):
        status, headers, body = post(
            "/users/account/role",
            world.admin,
            "/users/account/role",
            user_id=str(world.voter.user_id),
            role_name="Poll Manager",
            return_to=urlencode({"q": "voter", "status": "Approved", "page": "1"}),
        )
    assert status == HTTPStatus.SEE_OTHER, body
    location = headers["Location"]
    assert location.startswith("/users?") and "q=voter" in location
    assert "notice=saved" in location


def test_return_to_cannot_redirect_off_site(world: World) -> None:
    with mock.patch.object(GmailService, "send_email"):
        _, headers, _ = post(
            "/users/account/status",
            world.admin,
            "/users/account/status",
            user_id=str(world.voter.user_id),
            account_status="Suspended",
            return_to="//evil.example/&q=x&page=2",
        )
    assert headers["Location"].startswith("/users?")


def test_self_change_error_keeps_the_list_and_explains(world: World) -> None:
    status, _, body = post(
        "/users/account/role",
        world.admin,
        "/users/account/role",
        user_id=str(world.admin.user_id),
        role_name="Voter",
        return_to=RETURN_TO,
    )
    assert status == HTTPStatus.FORBIDDEN
    assert "cannot demote" in body


def test_filters_validate_on_the_combined_page(world: World) -> None:
    status, body = get("/users?start_date=nope&zip_code=12", world.admin)
    assert status == HTTPStatus.BAD_REQUEST
    assert "Enter a valid date" in body and "five ZIP digits" in body
    status, body = get("/users?zip_code=52242&role=Voter", world.admin)
    assert status == HTTPStatus.OK
    assert "voter@example.test" in body and "admin@example.test" not in body
