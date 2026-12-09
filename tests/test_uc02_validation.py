"""UC02 behavioral contracts using shared SQLAlchemy fixtures."""

from unittest import mock

from sqlmodel import select
import pytest

from models.dbservice import DBService
from models.users.account import Account
from models.users.user import User
from services.external import GmailService
from services.internal import accountService as creation, passwordSetupService as setup
from services.internal.accountService import AccountCreationValidationError
from services.security.hashing import generate_csrf_token, verify_password
from support.http import simulate_request
from support.uc02 import (
    _change,
    _create,
    _profile,
    _session_cookie,
    _totals,
    _user,
    account_data,
    ADMIN_TOKEN,
    DEMOTE_TOKEN,
    PASSWORD,
    POLL_TOKEN,
    VOTER_TOKEN,
)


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
        creation.create_account({}, ADMIN_TOKEN)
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
    invalid = dict(
        name="Bad Person",
        email="not-an-email",
        phone="123",
        carrier="NOT_A_CARRIER",
        dob="2999-01-01",
        address="123 Main Street",
        zip_code="501",
        zip_plus4="12x4",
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
        "zip_plus4",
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
    for token in (None, VOTER_TOKEN):
        with pytest.raises(PermissionError):
            creation.create_account(
                _profile("Voter", "blocked@example.com", "3195551999"), token
            )
    assert _totals() == before
    assert simulate_request("GET", "/users")[0] == 401
    for token in (POLL_TOKEN, ADMIN_TOKEN):
        assert (
            simulate_request("GET", "/users", cookie=f"session_token={token}")[0] == 200
        )
    assert (
        simulate_request("GET", "/users", cookie=f"session_token={VOTER_TOKEN}")[0]
        == 403
    )


def test_poll_manager_can_create_and_manage_voter_accounts() -> None:
    with mock.patch.object(GmailService, "send_email"):
        assert creation.create_account(
            _profile("Voter", "poll-created@example.com", "3195551998"), POLL_TOKEN
        )
        assert (
            _change("guarded-voter@example.com", "status", "Suspended", POLL_TOKEN)[0]
            == 200
        )
    saved = _user("guarded-voter@example.com")
    assert saved.role_name == "Voter" and saved.account_status == "Suspended"


@pytest.mark.parametrize("role", ["Administrator", "Poll Manager"])
def test_poll_manager_cannot_create_privileged_accounts(role: str) -> None:
    before = _totals()
    with mock.patch.object(GmailService, "send_email") as sender:
        with pytest.raises(PermissionError, match="Only an Administrator"):
            creation.create_account(
                _profile(role, "escalated@example.com", "3195551997"), POLL_TOKEN
            )
        status, _, body = simulate_request(
            "POST",
            "/users/create",
            {
                **_profile(role, "escalated@example.com", "3195551997"),
                "csrf_token": generate_csrf_token(POLL_TOKEN, "/users/create"),
            },
            cookie=f"session_token={POLL_TOKEN}",
        )
    assert status == 403 and b"Only an Administrator" in body
    assert not sender.called
    assert _totals() == before


@pytest.mark.parametrize("role", ["Administrator", "Poll Manager"])
def test_poll_manager_cannot_promote_a_voter(role: str) -> None:
    with mock.patch.object(GmailService, "send_email") as sender:
        status, _, _ = _change("guarded-voter@example.com", "role", role, POLL_TOKEN)
    assert status == 403 and not sender.called
    assert _user("guarded-voter@example.com").role_name == "Voter"


def test_poll_manager_cannot_manage_privileged_accounts() -> None:
    with mock.patch.object(GmailService, "send_email") as sender:
        for email in ("listed-admin@example.com", "demote-admin@example.com"):
            for action, value in (("role", "Voter"), ("status", "Suspended")):
                status, _, _ = _change(email, action, value, POLL_TOKEN)
                assert status == 403
    assert not sender.called
    for email in ("listed-admin@example.com", "demote-admin@example.com"):
        saved = _user(email)
        assert saved.role_name == "Administrator"
        assert saved.account_status == "Approved"


def test_poll_manager_cannot_resend_privileged_credentials() -> None:
    with mock.patch.object(GmailService, "send_email"):
        manager_id = _create("Poll Manager", "fresh-poll@example.com", "3195551996")
        voter_id = _create("Voter", "fresh-voter@example.com", "3195551995")
        with pytest.raises(PermissionError, match="Only an Administrator"):
            creation.resend_credentials(manager_id, POLL_TOKEN)
        assert creation.resend_credentials(voter_id, POLL_TOKEN).user_id == voter_id


def test_poll_manager_cannot_change_own_role_or_status() -> None:
    with mock.patch.object(GmailService, "send_email") as sender:
        for action, value in (("role", "Administrator"), ("status", "Suspended")):
            status, _, _ = _change(
                "directory-poll@example.com", action, value, POLL_TOKEN
            )
            assert status == 403
    assert not sender.called
    saved = _user("directory-poll@example.com")
    assert saved.role_name == "Poll Manager" and saved.account_status == "Approved"


def test_other_callers_cannot_change_roles_or_status() -> None:
    before = _totals()
    with mock.patch.object(GmailService, "send_email") as sender:
        for token in (None, VOTER_TOKEN):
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
    assert simulate_request("GET", "/users?status=Pending", cookie=cookie)[0] == 403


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
    stored = Account.get_by_id(created.user_id)
    assert stored is not None and bool(stored.must_change_password) is True
    assert verify_password("first-secret", stored.user.password_hash)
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
    replaced = DBService.execute(
        select(User).where(User.user_id == created.user_id)
    ).first()
    assert replaced is not None
    assert verify_password("second-secret", replaced.password_hash)
    assert not verify_password("first-secret", replaced.password_hash)
    with (
        mock.patch.object(
            creation.secrets, "token_urlsafe", return_value="third-secret"
        ),
        mock.patch.object(creation.GmailService, "send_email") as sent,
    ):
        resent = creation.resend_credentials(created.user_id, ADMIN_TOKEN)
    assert resent.notification_status == "sent" and sent.call_count == 1
    current = DBService.execute(
        select(User).where(User.user_id == created.user_id)
    ).first()
    assert current is not None
    token = setup.start_password_setup(created.user_id, current.password_hash)
    setup.complete_password_setup(token, "owner-password", "owner-password")
    assert _user(email).must_change_password is False
    with pytest.raises(ValueError):
        creation.resend_credentials(created.user_id, ADMIN_TOKEN)
