"""UC02 role management checks against one SQL upload."""

from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

import pytest

from db.init_db import split_statements
from models.account_creation import AccountCreationInput, AccountCreationValidationError
from models.accountdata import AccountData
from models.dbservice import DBService
from services.internal import accountCreationService as creation
from services.internal import passwordSetupService as setup
from services.external import GmailService
from services.security import session as sessions
from services.security.hashing import (
    generate_csrf_token,
    hash_password,
    hash_token,
    verify_password,
)
from support.http import simulate_request
from support.mysql_server import reset_test_data

PASSWORD = "plan-password"
PASSWORD_HASH = hash_password(PASSWORD, bytes.fromhex("22" * 16))
ADMIN_TOKEN = "directory-admin"
POLL_TOKEN = "directory-poll"
VOTER_TOKEN = "directory-voter"
DEMOTE_TOKEN = "demote-admin"
TEMPORARY_PASSWORD = "temporary-secret"
UC02_SQL = Path(__file__).resolve().parent / "support" / "uc02.sql"


@pytest.fixture(scope="module", autouse=True)
def test_input(test_schema: None) -> None:
    """Load support/uc02.sql once for every check in this module."""
    reset_test_data()
    with DBService.transaction() as cursor:
        cursor.execute("SET @password_hash = %s", (PASSWORD_HASH,))
        cursor.execute("SET @admin_token_hash = %s", (hash_token(ADMIN_TOKEN),))
        cursor.execute("SET @poll_token_hash = %s", (hash_token(POLL_TOKEN),))
        cursor.execute("SET @voter_token_hash = %s", (hash_token(VOTER_TOKEN),))
        cursor.execute("SET @demote_token_hash = %s", (hash_token(DEMOTE_TOKEN),))
        for statement in split_statements(UC02_SQL.read_text(encoding="utf-8")):
            cursor.execute(statement)


def _user(email: str) -> AccountData:
    row = DBService.get_row(
        "SELECT user_id FROM user_record WHERE email = %s", (email,)
    )
    assert row is not None
    loaded = AccountData.get_by_id(int(row["user_id"]))
    assert loaded is not None
    return loaded


def _users(**query: str) -> tuple[int, bytes]:
    path = "/users" if not query else f"/users?{urlencode(query)}"
    status, _, body = simulate_request(
        "GET", path, cookie=f"session_token={ADMIN_TOKEN}"
    )
    return status, body


def _change(
    email: str, action: str, value: str, token: str | None = ADMIN_TOKEN
) -> tuple[int, list[tuple[str, str]], bytes]:
    path = f"/users/account/{action}"
    return simulate_request(
        "POST",
        path,
        {
            "user_id": str(_user(email).user_id),
            "role_name" if action == "role" else "account_status": value,
            "csrf_token": generate_csrf_token(token, path),
            "session_token": ADMIN_TOKEN,
        },
        cookie=f"session_token={token}" if token else None,
    )


def _totals() -> dict[str, int]:
    totals: dict[str, int] = {}
    for table in ("account", "user_record", "address", "audit_event"):
        row = DBService.get_row(f"SELECT COUNT(*) AS total FROM {table}")
        assert row is not None
        totals[table] = int(row["total"])
    return totals


def _profile(role: str, email: str, phone: str) -> AccountCreationInput:
    return AccountCreationInput(
        name=f"Created {role}",
        email=email,
        phone=phone,
        carrier="VERIZON",
        dob="2000-01-02",
        address="123 Main Street",
        zip_code="01234",
        role_name=role,
    )


def _session_cookie(headers: list[tuple[str, str]]) -> str:
    for name, value in headers:
        if name == "Set-Cookie" and value.startswith("session_token="):
            return value.split(";", 1)[0]
    return ""


def _create(role: str, email: str, phone: str) -> int:
    admin_id = _user("directory-admin@example.com").user_id

    def send_email(_message: object) -> None:
        row = DBService.get_row(
            "SELECT a.account_status, a.must_change_password, r.role_name, "
            "ur.password_hash, ad.zip, ae.actor_user_id, ae.occurred_at "
            "FROM user_record AS ur "
            "JOIN account AS a ON a.user_id = ur.user_id "
            "JOIN role AS r ON r.role_id = a.role_id "
            "JOIN address AS ad ON ad.user_id = a.user_id "
            "JOIN audit_event AS ae ON ae.affected_user_id = a.user_id "
            "AND ae.action = 'account_created' WHERE ur.email = %s",
            (email,),
        )
        assert row is not None
        assert row["role_name"] == role
        assert row["account_status"] == "Approved"
        assert bool(row["must_change_password"]) is True
        assert row["zip"] == "01234"
        assert row["actor_user_id"] == admin_id
        assert row["occurred_at"] is not None
        assert verify_password(TEMPORARY_PASSWORD, row["password_hash"])
        assert TEMPORARY_PASSWORD not in row["password_hash"]

    with (
        mock.patch.object(
            creation.secrets, "token_urlsafe", return_value=TEMPORARY_PASSWORD
        ),
        mock.patch.object(creation.GmailService, "send_email", side_effect=send_email),
    ):
        result = creation.create_account(_profile(role, email, phone), ADMIN_TOKEN)
    assert result.notification_status == "sent"
    return result.user_id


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
    assert b"User management" in page[2] and b"Create an account" in page[2]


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
        simulate_request(
            "GET", "/requests/pending", cookie=f"session_token={old_token}"
        )[0]
        == 401
    )
    saved = _user("role-voter@example.com")
    assert saved.role_name == "Poll Manager"
    audit = DBService.get_row(
        "SELECT actor_user_id, affected_user_id, action, occurred_at "
        "FROM audit_event WHERE affected_user_id = %s AND action = 'role_changed'",
        (account.user_id,),
    )
    assert audit is not None
    assert audit["actor_user_id"] == admin_id
    assert audit["affected_user_id"] == account.user_id
    assert audit["occurred_at"] is not None
    status, headers, _ = simulate_request(
        "POST",
        "/login",
        {"email": "role-voter@example.com", "password": PASSWORD},
    )
    cookie = _session_cookie(headers)
    assert (
        status == 200
        and cookie
        and simulate_request("GET", "/users", cookie=cookie)[0] == 403
    )
    assert simulate_request("GET", "/requests/pending", cookie=cookie)[0] == 200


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
    audit = DBService.get_row(
        "SELECT actor_user_id, affected_user_id, action, occurred_at "
        "FROM audit_event WHERE affected_user_id = %s AND action = 'status_changed'",
        (account.user_id,),
    )
    assert audit is not None
    assert audit["actor_user_id"] == admin_id
    assert audit["occurred_at"] is not None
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


def test_duplicate_email_creates_nothing() -> None:
    before = _totals()
    with pytest.raises(AccountCreationValidationError) as failure:
        _create("Voter", " Taken@Example.com ", "3195551007")
    assert "email" in failure.value.errors
    assert _totals() == before


def test_duplicate_phone_creates_nothing() -> None:
    before = _totals()
    with pytest.raises(AccountCreationValidationError) as failure:
        _create("Voter", "other-phone@example.com", "(319) 555-0100")
    assert "phone" in failure.value.errors
    assert _totals() == before


def test_missing_account_fields_are_rejected() -> None:
    before = _totals()
    with pytest.raises(AccountCreationValidationError) as failure:
        creation.create_account(AccountCreationInput(), ADMIN_TOKEN)
    assert set(failure.value.errors) == {
        "name",
        "email",
        "phone",
        "carrier",
        "dob",
        "address",
        "zip_code",
        "role_name",
    }
    assert _totals() == before


def test_invalid_account_fields_are_rejected() -> None:
    before = _totals()
    invalid = AccountCreationInput(
        name="Bad Person",
        email="not-an-email",
        phone="123",
        carrier="NOT_A_CARRIER",
        dob="2999-01-01",
        address="123 Main Street",
        zip_code="501",
        role_name="Clerk",
    )
    with pytest.raises(AccountCreationValidationError) as failure:
        creation.create_account(invalid, ADMIN_TOKEN)
    assert {
        "email",
        "phone",
        "carrier",
        "dob",
        "zip_code",
        "role_name",
    } <= set(failure.value.errors)
    assert _totals() == before


def test_unsupported_role_is_rejected() -> None:
    before = _totals()
    with pytest.raises(AccountCreationValidationError) as failure:
        _create("Clerk", "clerk@example.com", "3195551008")
    assert "role_name" in failure.value.errors
    assert _totals() == before
    with mock.patch.object(GmailService, "send_email") as sender:
        assert _change("guarded-voter@example.com", "role", "Clerk")[0] == 400
    assert not sender.called and _user("guarded-voter@example.com").role_name == "Voter"


def test_multiple_roles_are_rejected() -> None:
    before = _totals()
    with pytest.raises(AccountCreationValidationError) as failure:
        _create("Administrator, Voter", "many-roles@example.com", "3195551009")
    assert "role_name" in failure.value.errors
    with mock.patch.object(GmailService, "send_email") as sender:
        assert (
            _change("guarded-voter@example.com", "role", "Administrator, Voter")[0]
            == 400
        )
        path = "/users/account/role"
        repeated = f"user_id={_user('guarded-voter@example.com').user_id}&role_name=Voter&role_name=Voter&csrf_token={generate_csrf_token(ADMIN_TOKEN, path)}"
        assert (
            simulate_request(
                "POST", path, repeated, cookie=f"session_token={ADMIN_TOKEN}"
            )[0]
            == 400
        )
    assert not sender.called and _totals() == before


def test_other_callers_cannot_create_accounts() -> None:
    before = _totals()
    for token in (None, POLL_TOKEN, VOTER_TOKEN):
        with pytest.raises(PermissionError):
            creation.create_account(
                _profile("Voter", "blocked@example.com", "3195551999"), token
            )
    assert _totals() == before
    assert simulate_request("GET", "/users")[0] == 401
    assert (
        simulate_request("GET", "/users", cookie=f"session_token={POLL_TOKEN}")[0]
        == 403
    )
    assert (
        simulate_request("GET", "/users", cookie=f"session_token={VOTER_TOKEN}")[0]
        == 403
    )


def test_other_callers_cannot_change_roles_or_status() -> None:
    before = _totals()
    with mock.patch.object(GmailService, "send_email") as sender:
        for token in (None, VOTER_TOKEN, POLL_TOKEN):
            for action, value in (("role", "Administrator"), ("status", "Suspended")):
                assert _change("guarded-voter@example.com", action, value, token)[
                    0
                ] == (401 if token is None else 403)
    assert not sender.called and _totals() == before
    saved = _user("guarded-voter@example.com")
    assert saved.role_name == "Voter" and saved.account_status == "Approved"


def test_demoted_administrator_loses_administrator_access() -> None:
    with mock.patch.object(GmailService, "send_email") as sender:
        assert _change("demote-admin@example.com", "role", "Voter")[0] == 200
    assert sender.call_count == 1
    assert (
        simulate_request("GET", "/users", cookie=f"session_token={DEMOTE_TOKEN}")[0]
        == 401
    )
    status, headers, _ = simulate_request(
        "POST",
        "/login",
        {"email": "demote-admin@example.com", "password": PASSWORD},
    )
    cookie = _session_cookie(headers)
    assert (
        status == 200
        and cookie
        and simulate_request("GET", "/users", cookie=cookie)[0] == 403
    )
    assert simulate_request("GET", "/requests/pending", cookie=cookie)[0] == 403


def test_failed_credential_email_can_be_resent_until_setup() -> None:
    email = "resend-voter@example.com"
    profile = _profile("Voter", email, "3195551010")
    with (
        mock.patch.object(
            creation.secrets, "token_urlsafe", return_value="first-secret"
        ),
        mock.patch.object(
            creation.GmailService, "send_email", side_effect=RuntimeError("smtp down")
        ),
    ):
        created = creation.create_account(profile, ADMIN_TOKEN)
    assert created.notification_status == "failed"
    stored = DBService.get_row(
        "SELECT password_hash, must_change_password FROM account AS a "
        "JOIN user_record AS ur ON ur.user_id = a.user_id WHERE a.user_id = %s",
        (created.user_id,),
    )
    assert stored is not None and bool(stored["must_change_password"]) is True
    assert verify_password("first-secret", stored["password_hash"])
    with (
        mock.patch.object(
            creation.secrets, "token_urlsafe", return_value="second-secret"
        ),
        mock.patch.object(
            creation.GmailService, "send_email", side_effect=RuntimeError("smtp down")
        ),
    ):
        failed_resend = creation.resend_credentials(created.user_id, ADMIN_TOKEN)
    assert failed_resend.notification_status == "failed"
    replaced = DBService.get_row(
        "SELECT password_hash FROM user_record WHERE user_id = %s",
        (created.user_id,),
    )
    assert replaced is not None
    assert verify_password("second-secret", replaced["password_hash"])
    assert not verify_password("first-secret", replaced["password_hash"])
    with (
        mock.patch.object(
            creation.secrets, "token_urlsafe", return_value="third-secret"
        ),
        mock.patch.object(creation.GmailService, "send_email") as sent,
    ):
        resent = creation.resend_credentials(created.user_id, ADMIN_TOKEN)
    assert resent.notification_status == "sent" and sent.call_count == 1
    current = DBService.get_row(
        "SELECT password_hash FROM user_record WHERE user_id = %s",
        (created.user_id,),
    )
    assert current is not None
    token = setup.start_password_setup(created.user_id, current["password_hash"])
    setup.complete_password_setup(token, "owner-password", "owner-password")
    assert _user(email).must_change_password is False
    with pytest.raises(ValueError):
        creation.resend_credentials(created.user_id, ADMIN_TOKEN)
