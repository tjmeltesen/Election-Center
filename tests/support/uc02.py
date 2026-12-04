"""UC02 fixtures and reusable assertions for public API tests."""

from unittest import mock
from urllib.parse import urlencode

from sqlmodel import func, select
import pytest

from models.auditing.audit import Audit
from models.dbservice import DBService
from models.users.account import Account
from models.users.address import Address
from models.users.user import User
from services.internal import accountService as creation
from services.security.hashing import (
    generate_csrf_token,
    hash_password,
    verify_password,
)
from support.database import reset_test_data
from support.http import simulate_request
from support.records import account

PASSWORD = "plan-password"
PASSWORD_HASH = hash_password(PASSWORD, bytes.fromhex("22" * 16))
ADMIN_TOKEN = "directory-admin"
POLL_TOKEN = "directory-poll"
VOTER_TOKEN = "directory-voter"
DEMOTE_TOKEN = "demote-admin"
TEMPORARY_PASSWORD = "temporary-secret"


@pytest.fixture(autouse=True)
def account_data(test_schema):
    """Reset management accounts for each independent scenario."""
    reset_test_data()
    rows = [
        (
            "directory-admin",
            "Directory Administrator",
            "Administrator",
            "Approved",
            ADMIN_TOKEN,
            None,
        ),
        (
            "directory-poll",
            "Directory Poll Manager",
            "Poll Manager",
            "Approved",
            POLL_TOKEN,
            None,
        ),
        ("directory-voter", "Directory Voter", "Voter", "Approved", VOTER_TOKEN, None),
        (
            "listed-admin",
            "Listed Administrator",
            "Administrator",
            "Approved",
            None,
            None,
        ),
        ("listed-poll", "Listed Poll Manager", "Poll Manager", "Pending", None, None),
        ("listed-voter", "Listed Voter", "Voter", "Suspended", None, None),
        ("taken", "Taken Account", "Voter", "Approved", None, "3195550100"),
        ("role-voter", "Role Voter", "Voter", "Approved", None, None),
        ("status-voter", "Status Voter", "Voter", "Approved", None, None),
        (
            "demote-admin",
            "Demote Administrator",
            "Administrator",
            "Approved",
            DEMOTE_TOKEN,
            None,
        ),
        ("guarded-voter", "Guarded Voter", "Voter", "Approved", None, None),
    ]
    with DBService.transaction() as session:
        for email, name, role, status, token, phone in rows:
            account(
                session,
                name=name,
                email=f"{email}@example.com",
                role=role,
                status=status,
                token=token,
                phone=phone,
                carrier="VERIZON" if phone else "Other",
                password_hash=PASSWORD_HASH,
            )


def _user(email: str) -> Account:
    person = DBService.execute(select(User).where(User.email == email)).one()
    loaded = Account.get_by_id(person.user_id)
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
    return {
        model.__tablename__: DBService.execute(
            select(func.count()).select_from(model)
        ).one()
        for model in (Account, User, Address, Audit)
    }


def _profile(role: str, email: str, phone: str) -> dict[str, str]:
    return dict(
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
        saved = _user(email.strip().lower())
        address = Address.get_by_user_id(saved.user_id)
        event = DBService.execute(
            select(Audit).where(
                Audit.affected_user_id == saved.user_id,
                Audit.action == "account_created",
            )
        ).one()
        assert saved.role.role_name == role
        assert saved.account_status == "Approved" and saved.must_change_password
        assert address.zip_code == "01234"
        assert event.actor_user_id == admin_id and event.occurred_at is not None
        assert verify_password(TEMPORARY_PASSWORD, saved.user.password_hash)
        assert TEMPORARY_PASSWORD not in saved.user.password_hash

    with (
        mock.patch.object(
            creation.secrets, "token_urlsafe", return_value=TEMPORARY_PASSWORD
        ),
        mock.patch.object(creation.GmailService, "send_email", side_effect=send_email),
    ):
        result = creation.create_account(_profile(role, email, phone), ADMIN_TOKEN)
    assert result.notification_status == "sent"
    return result.user_id
