"""UC02 behavioral contracts using shared SQLAlchemy fixtures."""

from unittest import mock

from sqlmodel import select

from models.auditing.audit import Audit
from models.dbservice import DBService
from models.users.address import Address
from services.external import GmailService
from services.security import session as sessions
from support.http import page_data, simulate_request
from support.uc02 import (
    _change,
    _create,
    _session_cookie,
    _user,
    _users,
    account_data,
    ADMIN_TOKEN,
    PASSWORD,
    VOTER_TOKEN,
)


def test_provisioned_administrator_opens_user_management() -> None:
    status, headers, body = simulate_request(
        "POST",
        "/login",
        {"email": "directory-admin@example.com", "password": PASSWORD},
    )
    assert status == 200 and b'href="/users"' in body
    cookie = _session_cookie(headers)
    page = simulate_request("GET", "/users", cookie=cookie)
    assert page[0] == 200
    assert page_data(page[2])["role"] == "Administrator"
    assert b'href="/users/create"' in page[2]


def test_account_settings_displays_optional_address() -> None:
    cookie = f"session_token={VOTER_TOKEN}"
    status, _, body = simulate_request("GET", "/account_settings", cookie=cookie)
    assert status == 200 and b"Directory Voter" in body
    voter = _user("directory-voter@example.com")
    Address.create(user_id=voter.user_id, street="12 Main Street", zip_code="01234")

    status, _, body = simulate_request("GET", "/account_settings", cookie=cookie)
    assert status == 200
    assert b'<form action="/users/update"' not in body
    assert page_data(body)["account"]["address"] == "12 Main Street"
    assert page_data(body)["account"]["zip_code"] == "01234"


def test_user_management_shows_roles_and_statuses() -> None:
    status, body = _users()
    text = body.decode()
    assert status == 200
    for label in (
        "Listed Administrator",
        "Listed Poll Manager",
        "Listed Voter",
        "Administrator",
        "Poll Manager",
        "Voter",
        "Approved",
        "Pending",
        "Suspended",
    ):
        assert label in text


def test_administrator_can_search_by_name_or_user_id() -> None:
    listed = _user("listed-voter@example.com")
    _, by_name = _users(q="Listed Voter")
    assert b"Listed Voter" in by_name and b"Listed Administrator" not in by_name
    _, by_id = _users(q=str(listed.user_id))
    assert b"listed-voter@example.com" in by_id
    assert b"Listed Administrator" not in by_id


def test_administrator_creates_an_administrator() -> None:
    assert _create("Administrator", "created-admin@example.com", "3195551001") > 0


def test_administrator_creates_a_poll_manager() -> None:
    assert _create("Poll Manager", "created-poll@example.com", "3195551002") > 0


def test_administrator_creates_a_voter() -> None:
    assert _create("Voter", "created-voter@example.com", "3195551003") > 0


def test_new_accounts_receive_distinct_user_ids() -> None:
    first = _create("Voter", "distinct-one@example.com", "3195551004")
    second = _create("Voter", "distinct-two@example.com", "3195551005")
    assert first != second


def test_administrator_changes_a_voter_to_poll_manager() -> None:
    account = _user("role-voter@example.com")
    admin_id = _user("directory-admin@example.com").user_id
    old_token = sessions.create_session(int(account.user_id or 0))
    detail = simulate_request(
        "GET",
        f"/users/account?user_id={account.user_id}",
        cookie=f"session_token={ADMIN_TOKEN}",
    )
    assert b"Administrator" in detail[2] and b"Poll Manager" in detail[2]
    assert b"Voter" in detail[2]
    assert b"/users/account/role" in detail[2]
    assert b"/users/account/status" in detail[2]
    with mock.patch.object(GmailService, "send_email") as sender:
        assert _change("role-voter@example.com", "role", "Poll Manager")[0] == 200
    assert sender.call_count == 1
    message = sender.call_args.args[0]
    assert message.to == "role-voter@example.com"
    assert all(value in message.body for value in ("Voter", "Poll Manager", "UTC"))
    assert "sign in" in message.body.lower()
    assert (
        simulate_request("GET", "/users", cookie=f"session_token={old_token}")[0] == 401
    )
    saved = _user("role-voter@example.com")
    assert saved.role_name == "Poll Manager"
    audit = DBService.execute(
        select(Audit).where(
            Audit.affected_user_id == account.user_id, Audit.action == "role_changed"
        )
    ).first()
    assert audit is not None
    assert audit.actor_user_id == admin_id
    assert audit.affected_user_id == account.user_id
    assert audit.occurred_at is not None
    status, headers, _ = simulate_request(
        "POST",
        "/login",
        {"email": "role-voter@example.com", "password": PASSWORD},
    )
    cookie = _session_cookie(headers)
    assert (
        status == 200
        and cookie
        and simulate_request("GET", "/users", cookie=cookie)[0] == 200
    )
    assert simulate_request("GET", "/users?status=Pending", cookie=cookie)[0] == 200


def test_administrator_changes_account_status() -> None:
    account = _user("status-voter@example.com")
    admin_id = _user("directory-admin@example.com").user_id
    old_token = sessions.create_session(int(account.user_id or 0))
    with mock.patch.object(GmailService, "send_email") as sender:
        assert _change("status-voter@example.com", "status", "Suspended")[0] == 200
    assert sender.call_count == 1
    assert all(
        value in sender.call_args.args[0].body
        for value in ("Approved", "Suspended", "UTC")
    )
    assert (
        simulate_request("GET", "/users", cookie=f"session_token={old_token}")[0] == 401
    )
    assert _user("status-voter@example.com").account_status == "Suspended"
    audit = DBService.execute(
        select(Audit).where(
            Audit.affected_user_id == account.user_id, Audit.action == "status_changed"
        )
    ).first()
    assert audit is not None
    assert audit.actor_user_id == admin_id
    assert audit.occurred_at is not None
    _, headers, body = simulate_request(
        "POST",
        "/login",
        {"email": "status-voter@example.com", "password": PASSWORD},
    )
    assert b"suspended" in body and _session_cookie(headers) == ""
    with mock.patch.object(GmailService, "send_email") as sender:
        assert _change("status-voter@example.com", "status", "Approved")[0] == 200
    assert sender.call_count == 1 and "sign in" in sender.call_args.args[0].body.lower()
    assert (
        simulate_request("GET", "/users", cookie=f"session_token={old_token}")[0] == 401
    )
    _, headers, _ = simulate_request(
        "POST", "/login", {"email": "status-voter@example.com", "password": PASSWORD}
    )
    assert _session_cookie(headers)
