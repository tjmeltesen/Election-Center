"""Account management operations exposed to request handlers."""

from models.accountdata import AccountData
from models.user_management import get_management_summary, list_for_management


def get_password_setup_state(user_id: int) -> bool:
    """Read the flag needed to offer credential resend in management."""
    account = AccountData.get_by_id(user_id)
    return bool(account and account.must_change_password)
