"""Account provisioning, management changes, credential delivery, and queries."""

import hmac
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from http import HTTPStatus
from pathlib import Path
from string import Template
from typing import Literal

from sqlalchemy.exc import IntegrityError

from models.auditing.audit import Audit
from models.auditing.audit_action import AuditAction
from models.dbservice import DBService
from models.users.account import Account
from models.users.address import Address
from models.users.role import Role
from models.users.user import User
from services.external import Email, GmailService
from services.logger import get_logger
from services.security.submissionValidation import normalize_role, validate_creation

NotificationStatus = Literal["sent", "failed", "superseded"]


@dataclass(frozen=True)
class AccountCreationResult:
    """Saved account identity and the separate credential-email outcome."""

    user_id: int
    notification_status: NotificationStatus


class AccountCreationValidationError(ValueError):
    """Sanitized provisioning field errors with their HTTP response status."""

    def __init__(
        self, errors: dict[str, str], status: HTTPStatus = HTTPStatus.BAD_REQUEST
    ) -> None:
        super().__init__("Account information is invalid")
        self.errors = errors
        self.status = status


logger = get_logger(__name__)
_DUPLICATE_KEY = re.compile(r"\bfor key ['`\"]([^'`\"]+)['`\"]", re.IGNORECASE)
_CREATION_EMAIL_TEMPLATE = (
    Path(__file__).resolve().parents[2]
    / "views"
    / "notifications"
    / "account_created.txt"
)


def create_account(
    data: Mapping[str, object], session_token: str | None
) -> AccountCreationResult:
    """Authorize and provision normalized form fields through the atomic models."""
    # Even direct service calls must authenticate before doing provisioning work.
    Audit.resolve_actor(session_token)
    try:
        normalized_account = validate_creation(data)
    except ValueError as error:
        raise AccountCreationValidationError(error.args[0]) from None
    temporary_password = secrets.token_urlsafe(24)
    password_hash = User.hash_for_storage(temporary_password)
    user_id = _save_created_account(normalized_account, session_token, password_hash)
    outcome = _send_creation_notification(
        user_id, normalized_account["email"], password_hash, temporary_password
    )
    return AccountCreationResult(user_id, outcome)


def _save_created_account(
    account_input: Mapping[str, str], session_token: str | None, password_hash: str
) -> int:
    """Persist the account graph and translate only known duplicate violations."""
    try:
        with DBService.transaction():
            role = Role.get_by_name(account_input["role_name"])
            if role is None:
                raise AccountCreationValidationError(
                    {"role_name": "Role does not exist"}
                )
            account = Account.create(
                role_id=role.role_id,
                account_status="Approved",
                session_token=session_token,
                must_change_password=True,
            )
            if account.user_id is None:
                raise RuntimeError("Account creation did not return an account ID")
            User.create(
                user_id=account.user_id,
                password_hash=password_hash,
                **{
                    name: account_input[name]
                    for name in ("email", "name", "phone", "carrier", "dob")
                },
            )
            Address.create(
                user_id=account.user_id,
                street=account_input["address"],
                zip_code=account_input["zip_code"],
            )
    except IntegrityError as error:
        match = _DUPLICATE_KEY.search(str(error.orig))
        field = match.group(1).rsplit(".", 1)[-1] if match else ""
        if getattr(error.orig, "args", (None,))[0] == 1062 and field in {
            "email",
            "phone",
        }:
            raise AccountCreationValidationError(
                {field: f"An account already uses this {field}"}, HTTPStatus.CONFLICT
            ) from None
        raise
    return account.user_id


def _send_creation_notification(
    user_id: int, email: str, password_hash: str, temporary_password: str
) -> NotificationStatus:
    """A post-commit send failure never changes the account-creation outcome."""
    try:
        with DBService.credential_lock(user_id):
            return _send_current_credentials(
                user_id, email, password_hash, temporary_password
            )
    except Exception as error:
        logger.error(
            "Credential email unavailable user_id=%s error_type=%s saved_account=retained",
            user_id,
            type(error).__name__,
            private=True,
        )
        return "failed"


def resend_credentials(
    user_id: int, session_token: str | None
) -> AccountCreationResult:
    """Reissue setup credentials atomically, then report the email outcome."""
    if user_id <= 0:
        raise ValueError("Select an existing account")
    with DBService.credential_lock(user_id):
        actor = Audit.resolve_actor(session_token)
        temporary_password = secrets.token_urlsafe(24)
        password_hash = User.hash_for_storage(temporary_password)
        with DBService.transaction():
            email = _replace_temporary_credentials(user_id, password_hash)
            Audit.create(
                actor_user_id=actor,
                affected_user_id=user_id,
                action=AuditAction.CREDENTIAL_REISSUED,
            )
        outcome = _send_current_credentials(
            user_id, email, password_hash, temporary_password
        )
    return AccountCreationResult(user_id, outcome)


def _replace_temporary_credentials(user_id: int, password_hash: str) -> str:
    """Replace eligible credentials and invalidate sessions through the models."""
    account = Account.get_by_id(user_id)
    if (
        account is None
        or account.user is None
        or account.account_status != "Approved"
        or not account.must_change_password
    ):
        raise ValueError(
            "Credential resend requires an Approved account awaiting password setup"
        )
    Account.replace_credentials(user_id, password_hash, require_setup=True)
    return account.user.email


def _send_current_credentials(
    user_id: int, email: str, password_hash: str, temporary_password: str
) -> NotificationStatus:
    try:
        current = Account.get_by_id(user_id)
        if (
            current is None
            or current.user is None
            or current.account_status != "Approved"
            or not current.must_change_password
            or not hmac.compare_digest(current.user.password_hash, password_hash)
        ):
            return "superseded"
        GmailService().send_email(_creation_email(email, temporary_password))
    except Exception as error:
        logger.error(
            "Credential email failed user_id=%s error_type=%s saved_credentials=retained",
            user_id,
            type(error).__name__,
            private=True,
        )
        return "failed"
    return "sent"


def _creation_email(email: str, temporary_password: str) -> Email:
    body = Template(_CREATION_EMAIL_TEMPLATE.read_text(encoding="utf-8")).substitute(
        email=email, temporary_password=temporary_password
    )
    return Email.build_email(
        to=email, subject="Your account is ready for password setup", body=body
    )


_CHANGE_EMAIL_TEMPLATE = (
    Path(__file__).resolve().parents[2]
    / "views"
    / "notifications"
    / "account_changed.txt"
)


@dataclass(frozen=True)
class AccountChangeNotice:
    """Safe change details rendered after a committed save."""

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
        body = Template(_CHANGE_EMAIL_TEMPLATE.read_text(encoding="utf-8")).substitute(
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
    account = Account.get_by_id(user_id)
    if account is None or account.user is None:
        raise ValueError("Account no longer available.")
    email = account.user.email
    if property_name == "role":
        role = Role.get_by_name(new_value)
        if role is None:
            raise ValueError("Account role does not exist")
        previous_value = account.role.role_name
        changes: dict[str, str | int] = {"role_id": role.role_id}
    else:
        previous_value = account.account_status
        changes = {"account_status": new_value}
    notice = AccountChangeNotice(
        email=email,
        property_name=property_name,
        previous_value=previous_value,
        new_value=new_value,
        account_status=(
            new_value if property_name == "status" else account.account_status
        ),
        setup_required=account.must_change_password,
        changed_at=datetime.now(timezone.utc),
    )
    # The model rechecks authority and policy, then notifies only after an actual change is saved.
    return account.update(session_token=session_token, notify=notice.send, **changes)
