"""Recovery delivery and credential replacement for Approved accounts."""

from models.users.account import Account
from models.dbservice import DBService
from models.users.recovery import Recovery
from models.users.user import User
from services.security.submissionValidation import valid_password
from services.external import Email, SMS, GmailService, PhoneService


def reset_password(
    new_password: str, confirmed_password: str, token: str | None
) -> int:
    """Update credentials, clear lockouts, consume resets and revoke sessions."""
    if not valid_password(new_password, confirmed_password):
        raise ValueError("Passwords must match and contain at least 7 characters")
    record = Recovery.get_by_token(token, verified=True)
    user_id: int = record["user_id"]
    password_hash = User.hash_for_storage(new_password)
    with DBService.credential_lock(user_id), DBService.transaction():
        account = Account.get_by_id(user_id)
        if (
            account is None
            or account.user is None
            or account.account_status != "Approved"
        ):
            raise ValueError("Account is unavailable for password setup or recovery")
        record = Recovery.get_by_token(token, verified=True)
        if record["user_id"] != user_id:
            raise ValueError("Recovery session does not match the account")
        Account.replace_credentials(user_id, password_hash, require_setup=False)
    return user_id


def send_recovery_email(email: str, code: str) -> None:
    message = Email.build_email(
        to=email,
        subject="Password Recovery",
        body=f"You requested a password change. Please enter the code to reset your password: {code}",
    )
    GmailService().send_email(message)


def send_recovery_sms(phone: str, carrier: str, code: str) -> None:
    message = SMS.build_sms(
        to=phone,
        body=f"You requested a password change. Please enter the code to reset your password: {code}",
        subject="Password Recovery",
        carrier=carrier,
    )
    PhoneService().send_sms(message)
