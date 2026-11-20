"""Recovery delivery and credential replacement for Approved accounts."""

from models.accountdata import AccountData
from models.dbservice import DBService
from models.recoverydata import RecoveryDBConnector
from models.userdata import UserData
from services.security.session import revoke_user_sessions
from services.security.submissionValidation import valid_password
from services.external import Email, SMS, GmailService, PhoneService


def reset_password(
    new_password: str, confirmed_password: str, token: str | None
) -> int:
    """Update credentials, clear lockouts, consume resets and revoke sessions."""
    if not valid_password(new_password, confirmed_password):
        raise ValueError("Passwords must match and contain at least 7 characters")
    record = RecoveryDBConnector.get_by_token(token, verified=True)
    user_id: int = record["user_id"]
    password_hash = UserData.hash_for_storage(new_password)
    with DBService.credential_lock(user_id):
        account = AccountData.get_by_id(user_id)
        if (
            account is None
            or account.user_record is None
            or account.account_status != "Approved"
        ):
            raise ValueError("Account is unavailable for password setup or recovery")
        record = RecoveryDBConnector.get_by_token(token, verified=True)
        if record["user_id"] != user_id:
            raise ValueError("Recovery session does not match the account")
        UserData.save_password_hash(user_id, password_hash)
        RecoveryDBConnector.consume_for_user(user_id)
        revoke_user_sessions(user_id)
        AccountData.reset_login_state(user_id)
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
