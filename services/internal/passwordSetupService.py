"""Temporary credentials authorize password setup, never normal role functions."""

import hmac

from models.users.account import Account
from models.dbservice import DBService
from models.users.user import User
from services.security import session
from services.security.submissionValidation import valid_password


def get_approved_account(user_id: int) -> Account:
    """Read account and credential state before replacing credentials."""
    account = Account.get_by_id(user_id)
    if account is None or account.user is None or account.account_status != "Approved":
        raise ValueError("Account is unavailable for password setup or recovery")
    return account


def start_password_setup(user_id: int, expected_password_hash: str) -> str:
    """Bind a restricted session to the temporary credential just verified at login."""
    with DBService.credential_lock(user_id):
        account = get_approved_account(user_id)
        assert account.user is not None
        if not account.must_change_password or not hmac.compare_digest(
            account.user.password_hash, expected_password_hash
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
    password_hash = User.hash_for_storage(new_password)
    with DBService.credential_lock(user_id), DBService.transaction():
        account = get_approved_account(user_id)
        _require_live_setup_session(token, user_id, account)
        assert account.user is not None
        if account.user.password_matches(new_password):
            raise ValueError("Choose a password different from the temporary password")
        Account.replace_credentials(user_id, password_hash, require_setup=False)
    return user_id


def _require_live_setup_session(
    token: str | None,
    user_id: int,
    account: Account,
) -> None:
    if not token or not account.must_change_password:
        raise ValueError("Password setup is no longer available")
    setup_session = session.get_setup_session(token)
    if setup_session is None or setup_session["user_id"] != user_id:
        raise ValueError("Password setup session is invalid or expired")
