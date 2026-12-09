"""Recovery delivery, cookie binding, bounded attempts, and failure propagation."""

from datetime import datetime, timedelta, timezone
from unittest import mock

from sqlmodel import select
import pytest

from controllers import recovery
from models.dbservice import DBService
from models.users.account import Account
from models.users.recovery import Recovery
from models.users.user import User
from services.internal import recoveryService
from services.security import hashing
from support.database import reset_test_data
from support.records import account

EMAIL, PHONE, CODE, TOKEN = (
    "voter@example.com",
    "3195550123",
    "123456",
    "random-recovery-token",
)
USER_ID = 42


def test_send_recovery_email():
    with mock.patch.object(recoveryService.GmailService, "send_email") as send:
        recoveryService.send_recovery_email(EMAIL, CODE)
    assert send.call_args.args[0].to == EMAIL
    assert CODE in send.call_args.args[0].body


def test_send_recovery_sms():
    with mock.patch.object(recoveryService.PhoneService, "send_sms") as send:
        recoveryService.send_recovery_sms(PHONE, "VERIZON", CODE)
    assert send.call_args.args[0].to == PHONE
    assert CODE in send.call_args.args[0].body


@pytest.mark.parametrize(
    "identifier, lookup, delivery",
    [
        (EMAIL, "get_by_email", "send_recovery_email"),
        (PHONE, "get_by_phone", "send_recovery_sms"),
    ],
)
def test_start_recovery_sets_cookie_and_persists_only_hash(
    identifier, lookup, delivery
):
    user = User(
        user_id=USER_ID,
        email=EMAIL,
        name="Voter",
        phone=PHONE,
        carrier="VERIZON",
        password_hash="scrypt$test",
    )
    account = Account(user_id=USER_ID, role_id=3, account_status="Approved", user=user)
    expires = datetime.now(timezone.utc) + timedelta(minutes=10)
    with (
        mock.patch.object(User, lookup, return_value=user),
        mock.patch.object(Account, "get_by_id", return_value=account),
        mock.patch.object(
            recovery, "generate_token", return_value=(TOKEN, hashing.hash_token(TOKEN))
        ),
        mock.patch.object(
            recovery,
            "generate_one_time_code",
            return_value=(CODE, hashing.hash_token(CODE), expires),
        ),
        mock.patch.object(Recovery, "create") as create,
        mock.patch.object(recoveryService, delivery) as send,
    ):
        response = recovery.submit_recovery(identifier)
    assert response.location == "/code_confirmation.html"
    assert f"recovery_token={TOKEN}; HttpOnly" in response.headers["Set-Cookie"]
    assert "Max-Age=600" in response.headers["Set-Cookie"]
    create.assert_called_once_with(
        user_id=USER_ID,
        code_hash=hashing.hash_token(CODE),
        session_token_hash=hashing.hash_token(TOKEN),
        expires_at=expires.replace(tzinfo=None),
    )
    assert send.call_args.args[0] == identifier


def test_unknown_user_cannot_start_recovery():
    with mock.patch.object(User, "get_by_email", return_value=None):
        response = recovery.submit_recovery(EMAIL)
    assert response.status == 400 and b"Unable to start recovery" in response.body


def test_invalid_identifier_cannot_start_recovery():
    response = recovery.submit_recovery("not-an-email")
    assert response.status == 400 and b"Enter a valid email address" in response.body


def test_invalid_confirmation_stays_on_code_form():
    with mock.patch.object(Recovery, "validate_recovery_code", side_effect=ValueError):
        response = recovery.one_time_code_validation(CODE, None)
    assert response.status == 400 and b"Invalid or expired code" in response.body
    assert b'"screen": "CodeConfirmationView"' in response.body


@pytest.fixture
def recovery_record(test_schema):
    reset_test_data()
    with DBService.transaction() as session:
        owner = account(session, name="Voter", email=EMAIL, password_hash="scrypt$test")
        user_id = owner.user_id
    return Recovery.create(
        user_id=user_id,
        code_hash=hashing.hash_token(CODE),
        session_token_hash=hashing.hash_token(TOKEN),
        expires_at=datetime.now(timezone.utc).replace(tzinfo=None)
        + timedelta(minutes=10),
    )


@pytest.mark.parametrize("code", ["999999", "bad", CODE])
def test_code_attempt_is_saved_before_wrong_code_raises(recovery_record, code):
    if code == CODE:
        Recovery.validate_recovery_code(TOKEN, code)
    else:
        with pytest.raises(ValueError):
            Recovery.validate_recovery_code(TOKEN, code)
    saved = DBService.execute(
        select(Recovery).where(Recovery.reset_id == recovery_record.reset_id)
    ).one()
    assert saved.attempts == int(code != CODE)
    assert (saved.verified_at is not None) == (code == CODE)


@pytest.mark.parametrize(
    "changes",
    [
        {"used_at": datetime(2020, 1, 1)},
        {"expires_at": datetime(2020, 1, 1)},
        {"attempts": 5},
    ],
)
def test_unusable_recovery_cannot_record_another_attempt(recovery_record, changes):
    recovery_record.update(**changes)
    with pytest.raises(ValueError):
        Recovery.validate_recovery_code(TOKEN, CODE)
    saved = DBService.execute(
        select(Recovery).where(Recovery.reset_id == recovery_record.reset_id)
    ).one()
    assert saved.verified_at is None
    assert saved.attempts == changes.get("attempts", 0)


def test_missing_cookie_cannot_validate_or_reset():
    with mock.patch.object(DBService, "execute") as execute:
        for action in (
            lambda: Recovery.validate_recovery_code(None, CODE),
            lambda: recoveryService.reset_password("password1", "password1", None),
        ):
            with pytest.raises(ValueError):
                action()
    execute.assert_not_called()


def test_credential_replacement_failure_is_not_swallowed():
    from contextlib import nullcontext

    account = Account(
        user_id=USER_ID,
        role_id=3,
        account_status="Approved",
        user=User(user_id=USER_ID, email=EMAIL, password_hash="scrypt$test"),
    )
    with (
        mock.patch.object(Recovery, "get_by_token", return_value={"user_id": USER_ID}),
        mock.patch.object(Account, "get_by_id", return_value=account),
        mock.patch.object(DBService, "transaction", side_effect=nullcontext),
        mock.patch.object(
            Account,
            "replace_credentials",
            side_effect=RuntimeError("revocation failed"),
        ),
    ):
        with pytest.raises(RuntimeError, match="revocation failed"):
            recoveryService.reset_password("password1", "password1", TOKEN)


@pytest.mark.parametrize(
    "password, confirm", [("short", "short"), ("password1", "password2")]
)
def test_invalid_password_cannot_change_database(password, confirm):
    with mock.patch.object(DBService, "execute") as execute:
        with pytest.raises(ValueError):
            recoveryService.reset_password(password, confirm, TOKEN)
    execute.assert_not_called()
