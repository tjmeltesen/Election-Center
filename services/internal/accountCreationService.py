"""Provisioning and credential email; plaintext credentials live only in memory."""

import hmac
import secrets
from dataclasses import asdict
from http import HTTPStatus
from pathlib import Path
from string import Template

from models.account_creation import (
    AccountCreationInput,
    AccountCreationResult,
    AccountCreationValidationError,
    NotificationStatus,
)
from models.account_errors import DuplicateAccountField
from models.accountdata import AccountData
from models.auditdata import AuditAction, AuditData
from models.dbservice import DBService
from models.recoverydata import RecoveryDBConnector
from models.userdata import UserData
from services.external import Email, GmailService
from services.logger import get_logger
from services.security.submissionValidation import validate_creation
from services.security.session import revoke_user_sessions

logger = get_logger(__name__)
_EMAIL_TEMPLATE = (
    Path(__file__).resolve().parents[2]
    / "views"
    / "notifications"
    / "account_created.txt"
)


def create_account(
    data: AccountCreationInput, session_token: str | None
) -> AccountCreationResult:
    # Even direct service calls must authenticate before doing provisioning work.
    AuditData.resolve_actor(session_token)
    normalized_account = validate_creation(data)
    temporary_password = secrets.token_urlsafe(24)
    password_hash = UserData.hash_for_storage(temporary_password)
    user_id = _save_created_account(normalized_account, session_token, password_hash)
    outcome = _send_creation_notification(
        user_id, normalized_account.email, password_hash, temporary_password
    )
    return AccountCreationResult(user_id, outcome)


def _save_created_account(
    account_input: AccountCreationInput, session_token: str | None, password_hash: str
) -> int:
    """Persist the account graph and translate only known duplicate violations."""
    try:
        account = AccountData.create(
            **asdict(account_input),
            password_hash=password_hash,
            account_status="Approved",
            session_token=session_token,
            must_change_password=True,
            raise_duplicate_errors=True,
        )
    except DuplicateAccountField as error:
        raise AccountCreationValidationError(
            {error.field: f"An account already uses this {error.field}"},
            HTTPStatus.CONFLICT,
        ) from None
    if account is None or account.user_id is None:
        raise RuntimeError("Account creation did not return an account")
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
    if user_id <= 0:
        raise ValueError("Select an existing account")
    with DBService.credential_lock(user_id):
        temporary_password = secrets.token_urlsafe(24)
        password_hash = UserData.hash_for_storage(temporary_password)
        actor = AuditData.resolve_actor(session_token)
        email = _replace_temporary_credentials(user_id, password_hash)
        AuditData.create(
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
    account = AccountData.get_by_id(user_id)
    if (
        account is None
        or account.user_record is None
        or account.account_status != "Approved"
        or not account.must_change_password
    ):
        raise ValueError(
            "Credential resend requires an Approved account awaiting password setup"
        )
    UserData.save_password_hash(user_id, password_hash)
    revoke_user_sessions(user_id)
    RecoveryDBConnector.consume_for_user(user_id)
    return account.user_record.email


def _send_current_credentials(
    user_id: int, email: str, password_hash: str, temporary_password: str
) -> NotificationStatus:
    try:
        current = AccountData.get_by_id(user_id)
        if (
            current is None
            or current.user_record is None
            or current.account_status != "Approved"
            or not current.must_change_password
            or not hmac.compare_digest(current.user_record.password_hash, password_hash)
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
    body = Template(_EMAIL_TEMPLATE.read_text(encoding="utf-8")).substitute(
        email=email, temporary_password=temporary_password
    )
    return Email.build_email(
        to=email, subject="Your account is ready for password setup", body=body
    )
