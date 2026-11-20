"""Separate account changes with one best-effort email after each committed save."""

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from string import Template

from models.accountdata import AccountData
from services.external import Email, GmailService
from services.security.submissionValidation import normalize_role

_EMAIL_TEMPLATE = (
    Path(__file__).resolve().parents[2]
    / "views"
    / "notifications"
    / "account_changed.txt"
)


@dataclass(frozen=True)
class AccountChangeNotice:
    email: str
    property_name: str
    previous_value: str
    new_value: str
    account_status: str
    setup_required: bool
    changed_at: datetime

    def send(self) -> None:
        """Render only the change and access consequences, without personal records."""
        if self.account_status == "Suspended":
            access = (
                "Your account is suspended. You cannot sign in or access the system."
            )
        else:
            access = "Sign in again to use your account with its current permissions."
            if self.setup_required:
                access += (
                    " You must complete password setup before accessing the system."
                )
        body = Template(_EMAIL_TEMPLATE.read_text(encoding="utf-8")).substitute(
            property_name=self.property_name,
            previous_value=self.previous_value,
            new_value=self.new_value,
            changed_at=self.changed_at.strftime("%Y-%m-%d %H:%M:%S UTC"),
            access=access,
        )
        GmailService().send_email(
            Email.build_email(
                to=self.email,
                subject=f"Your account {self.property_name} has changed",
                body=body,
            )
        )


def change_role(user_id: int, role_name: str, session_token: str | None) -> bool:
    """Replace the single role without changing account status."""
    role = normalize_role(role_name)
    if role is None:
        raise ValueError("Select exactly one supported role.")
    return _change_account(user_id, "role", role, session_token)


def change_status(user_id: int, account_status: str, session_token: str | None) -> bool:
    """Suspend or restore an account without changing its role or setup flag."""
    if account_status not in {"Approved", "Suspended"}:
        raise ValueError("Select Approved or Suspended.")
    return _change_account(user_id, "status", account_status, session_token)


def _change_account(
    user_id: int, property_name: str, new_value: str, session_token: str | None
) -> bool:
    if user_id <= 0:
        raise ValueError("Select an existing account.")
    account = AccountData.get_by_id(user_id)
    if account is None or account.user_record is None:
        raise ValueError("Account no longer available.")
    email = account.user_record.email
    # Management does not edit credentials or other user-record fields.
    account.user_record = None
    if property_name == "role":
        previous_value = account.role_name
        account.role_name = new_value
    else:
        previous_value = account.account_status
        account.account_status = new_value
    notice = AccountChangeNotice(
        email=email,
        property_name=property_name,
        previous_value=previous_value,
        new_value=new_value,
        account_status=account.account_status,
        setup_required=account.must_change_password,
        changed_at=datetime.now(timezone.utc),
    )
    # The model rechecks authority and policy, then notifies only after an actual change is saved.
    return account.update(session_token=session_token, notify=notice.send)
