"""Temporary credentials authorize password setup, never normal role functions."""

import hmac

from models.accountdata import AccountData
from models.dbservice import DBService
from models.recoverydata import RecoveryDBConnector
from models.userdata import UserData
from services.security import session
from services.security.submissionValidation import valid_password


def get_approved_account(user_id: int) -> AccountData:
    """Read account and credential state before replacing credentials."""
    account = AccountData.get_by_id(user_id)
    if (
        account is None
        or account.user_record is None
        or account.account_status != "Approved"
    ):
        raise ValueError("Account is unavailable for password setup or recovery")
    return account


def start_password_setup(user_id: int, expected_password_hash: str) -> str:
    """Bind a restricted session to the temporary credential just verified at login."""
    with DBService.credential_lock(user_id):
        account = get_approved_account(user_id)
        assert account.user_record is not None
        if not account.must_change_password or not hmac.compare_digest(
            account.user_record.password_hash, expected_password_hash
        ):
            raise ValueError("Temporary credentials have changed; sign in again")
        return session.create_session(user_id)


def complete_password_setup(
    token: str | None, new_password: str, confirmed_password: str
) -> int:
    """Replace temporary credentials and require a fresh ordinary login."""
    if not valid_password(new_password, confirmed_password):
        raise ValueError("Passwords must match and contain at least 7 characters")
    setup_session = session.get_setup_session(token)
    if setup_session is None:
        raise ValueError("Password setup session is invalid or expired")
    user_id: int = setup_session["user_id"]
    password_hash = UserData.hash_for_storage(new_password)
    with DBService.credential_lock(user_id):
        account = get_approved_account(user_id)
        _require_live_setup_session(token, user_id, account)
        assert account.user_record is not None
        if account.user_record.password_matches(new_password):
            raise ValueError("Choose a password different from the temporary password")
        UserData.save_password_hash(user_id, password_hash)
        session.revoke_user_sessions(user_id)
        RecoveryDBConnector.consume_for_user(user_id)
        AccountData.reset_login_state(user_id)
    return user_id


def _require_live_setup_session(
    token: str | None,
    user_id: int,
    account: AccountData,
) -> None:
    if not token or not account.must_change_password:
        raise ValueError("Password setup is no longer available")
    setup_session = session.get_setup_session(token)
    if setup_session is None or setup_session["user_id"] != user_id:
        raise ValueError("Password setup session is invalid or expired")
