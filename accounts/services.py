"""Domain services for accounts, authentication, recovery, reviews, and voter search."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from http import HTTPStatus
from typing import Any, Literal

from django.conf import settings
from django.contrib.auth.hashers import check_password
from django.contrib.sessions.models import Session as DjangoSession
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from accounts.document_storage import read_document, remove_documents, stage_documents
from accounts.models import (
    Account,
    AccountRole,
    AccountStatus,
    Address,
    IdentificationEvidence,
    PasswordReset,
    ProfileRequest,
    RequestStatus,
)
from auditing.models import AuditAction, AuditEvent
from common.messaging import send_email_safe, send_sms_safe
from common.validators import (
    CARRIER_DOMAINS,
    CODE_6_RE,
    EMAIL_RE,
    PHONE_10_RE,
    ZIP_PLUS4_RE,
    ZIP_RE,
    has_control_chars,
    normalize_email,
    normalize_phone,
    normalize_whitespace,
    parse_dob,
    parse_positive_int,
    valid_password,
)

logger = logging.getLogger(__name__)

MAX_FAILED_ATTEMPTS = 3
LOCKOUT_MINUTES = 15
MAX_RECOVERY_ATTEMPTS = 5
RECOVERY_EXPIRY_MINUTES = 10
VOTER_SEARCH_PAGE_SIZE = 50
ACCOUNT_MANAGEMENT_PAGE_SIZE = 25
MAX_SEARCH_AGE = 130
MAX_PAGE = 1_000_000

ALLOWED_ROLES = frozenset(AccountRole.values)
ALLOWED_STATUSES = frozenset(AccountStatus.values)
MANAGER_ROLES = frozenset({AccountRole.ADMINISTRATOR, AccountRole.POLL_MANAGER})
PRIVILEGED_ACCOUNT_DENIED = (
    "Only an Administrator can create or manage Administrator and Poll Manager accounts."
)

_PHONE_TEXT_RE = re.compile(r"^[0-9()+.\s-]+$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DUMMY_HASH = (
    "scrypt$16384$saltsaltsalt$8$5$"
    "SUqcRptOg8t/DABCgr0oK3gCTkP+EB1uLu4E9tP/4ate4w7Yl460QOphYxbQk56baCO8fcJcFn+toegi/xcPZA=="
)

NotificationStatus = Literal["sent", "failed", "superseded"]


class AccountValidationError(ValueError):
    """Validation error carrying sanitized field messages and HTTP status."""

    def __init__(
        self,
        errors: dict[str, str],
        status: HTTPStatus = HTTPStatus.BAD_REQUEST,
        message: str = "Account information is invalid.",
    ) -> None:
        super().__init__(message)
        self.errors = errors
        self.status = status


class AuthenticationError(ValueError):
    """Authentication failure with a machine-readable reason code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ReviewConflict(ValueError):
    """Profile request is no longer eligible for a first decision."""


@dataclass(frozen=True)
class AccountCreationResult:
    """Saved account identity and credential notification delivery outcome."""

    user_id: int
    notification_status: NotificationStatus
    account: Account | None = None


@dataclass(frozen=True)
class VoterSummary:
    """Single row in paginated voter search results."""

    voter_id: int
    name: str
    zip: str | None
    precinct: str | None
    status: str


@dataclass
class VoterPage:
    """Paginated voter search response."""

    voters: list[VoterSummary] = field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = VOTER_SEARCH_PAGE_SIZE
    sort: str = "name"
    direction: str = "asc"

    @property
    def pages(self) -> int:
        return max(1, (self.total + self.page_size - 1) // self.page_size)

    @property
    def first(self) -> int:
        return (self.page - 1) * self.page_size + 1 if self.voters else 0

    @property
    def last(self) -> int:
        return self.first + len(self.voters) - 1 if self.voters else 0


@dataclass(frozen=True)
class ProfileField:
    """Ordered label/value entry for role-filtered voter profile rendering."""

    label: str
    value: str


@dataclass
class AccountManagementPage:
    """Paginated account management listing."""

    accounts: list[Account] = field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = ACCOUNT_MANAGEMENT_PAGE_SIZE

    @property
    def pages(self) -> int:
        return max(1, (self.total + self.page_size - 1) // self.page_size)


def _require_positive_int(value: Any, message: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(message)
    return value


def _hash_token(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _require_manager(actor: Account) -> None:
    if (
        actor is None
        or not getattr(actor, "is_authenticated", False)
        or actor.account_status != AccountStatus.APPROVED
        or actor.must_change_password
        or actor.role not in MANAGER_ROLES
    ):
        raise PermissionError("You do not have permission to perform this action.")


def _require_account_authority(actor: Account, *target_roles: str) -> None:
    _require_manager(actor)
    if actor.role == AccountRole.ADMINISTRATOR:
        return
    if actor.role == AccountRole.POLL_MANAGER and set(target_roles) <= {
        AccountRole.VOTER
    }:
        return
    raise PermissionError(PRIVILEGED_ACCOUNT_DENIED)


def _revoke_user_sessions(user_id: int) -> None:
    """Invalidate active Django DB sessions belonging to user_id."""
    target = str(user_id)
    now = timezone.now()
    to_delete: list[str] = []
    for session in DjangoSession.objects.filter(expire_date__gte=now):
        try:
            if str(session.get_decoded().get("_auth_user_id", "")) == target:
                to_delete.append(session.session_key)
        except Exception:
            continue
    if to_delete:
        DjangoSession.objects.filter(session_key__in=to_delete).delete()


def _snapshot_started() -> None:
    """Snapshot any started elections before mutating voter addresses/precincts."""
    for module_path, fn_names in (
        ("elections.services", ("snapshot_started_elections", "snapshot_started")),
        ("geography.services", ("snapshot_started", "snapshot_started_elections")),
    ):
        try:
            module = __import__(module_path, fromlist=["*"])
        except ImportError:
            continue
        for name in fn_names:
            fn = getattr(module, name, None)
            if callable(fn):
                fn()
                return


def _assign_precinct(user_id: int, actor_user_id: int) -> None:
    from geography.services import assign_voter_precinct

    assign_voter_precinct(user_id, actor_user_id=actor_user_id)


def _validate_phone(raw_phone: Any, *, required: bool) -> str | None:
    text = str(raw_phone or "").strip()
    if not text:
        if required:
            raise ValueError("Phone is required")
        return None
    digits = normalize_phone(text)
    if not _PHONE_TEXT_RE.fullmatch(text) or not digits or not PHONE_10_RE.fullmatch(digits):
        raise ValueError("Enter a 10-digit phone number")
    return digits


def _validate_carrier(raw_carrier: Any, *, required: bool) -> str:
    text = str(raw_carrier or "").strip()
    if not text:
        if required:
            raise ValueError("Carrier is required")
        return "Other"
    if len(text) > 100 or text not in CARRIER_DOMAINS:
        raise ValueError("Select a supported carrier")
    return text


def _validate_dob(raw_dob: Any, *, required: bool) -> date | None:
    if isinstance(raw_dob, date) and not isinstance(raw_dob, datetime):
        if raw_dob > timezone.now().date():
            raise ValueError("Date of birth cannot be in the future")
        return raw_dob
    text = str(raw_dob or "").strip()
    if not text:
        if required:
            raise ValueError("Date of birth is required")
        return None
    parsed = parse_dob(text)
    if parsed is None:
        raise ValueError("Enter a valid date of birth not in the future")
    return parsed


def _validate_zip_pair(
    raw_zip: Any, raw_plus4: Any, *, zip_required: bool
) -> tuple[str | None, str | None]:
    zip_code = str(raw_zip or "").strip() or None
    zip_plus4 = str(raw_plus4 or "").strip() or None
    if zip_code is None:
        if zip_required:
            raise ValueError({"zip_code": "ZIP must contain five digits"})
        if zip_plus4 is not None:
            raise ValueError({"zip_code": "ZIP code is required with ZIP+4"})
        return None, None
    if not ZIP_RE.fullmatch(zip_code):
        raise ValueError({"zip_code": "ZIP must contain five digits"})
    if zip_plus4 is not None and not ZIP_PLUS4_RE.fullmatch(zip_plus4):
        raise ValueError({"zip_plus4": "ZIP+4 extension must contain four digits"})
    return zip_code, zip_plus4


def _check_unique_contact(
    *, email: str | None = None, phone: str | None = None, exclude_user_id: int | None = None
) -> None:
    errors: dict[str, str] = {}
    qs = Account.objects.all()
    if exclude_user_id is not None:
        qs = qs.exclude(user_id=exclude_user_id)
    if email and qs.filter(email=email).exists():
        errors["email"] = "An account already uses this email"
    if phone and qs.filter(phone=phone).exists():
        errors["phone"] = "An account already uses this phone"
    if errors:
        raise AccountValidationError(errors, HTTPStatus.CONFLICT)


def _send_temp_credentials_notice(
    account: Account, temporary_password: str
) -> NotificationStatus:
    subject = "Your account is ready for password setup"
    body = (
        f"An Elections Center account has been created for {account.email}.\n\n"
        f"Temporary password: {temporary_password}\n\n"
        "Sign in and choose a new password before using the account. "
        "If you did not expect this account, contact your election office.\n"
    )
    email_ok = send_email_safe(account.email, subject, body)
    if account.phone and CARRIER_DOMAINS.get(account.carrier):
        send_sms_safe(account.phone, account.carrier, subject, body)
    return "sent" if email_ok else "failed"


def _send_change_notice(
    *,
    email: str,
    property_name: str,
    previous_value: str,
    new_value: str,
    account_status: str,
    setup_required: bool,
    changed_at: datetime,
) -> None:
    if account_status == AccountStatus.SUSPENDED:
        access = "Your account is suspended. You cannot sign in or access the system."
    else:
        access = "Sign in again to use your account with its current permissions."
        if setup_required:
            access += " You must complete password setup before accessing the system."
    body = (
        f"Your Elections Center account {property_name} has changed.\n"
        f"Previous value: {previous_value}\n"
        f"New value: {new_value}\n"
        f"Changed at: {changed_at:%Y-%m-%d %H:%M:%S} UTC\n\n"
        f"{access}\n"
    )
    send_email_safe(email, f"Your account {property_name} has changed", body)


# ---------------------------------------------------------------------------
# Authentication & Password Setup
# ---------------------------------------------------------------------------


def authenticate_account(email: str, password: str) -> Account:
    """Authenticate an account with constant-time miss work, lockout, and status checks."""
    normalized = normalize_email(email)
    account = Account.objects.select_related("precinct").filter(email=normalized).first()
    if account is None:
        check_password(password, _DUMMY_HASH)
        raise AuthenticationError(
            "invalid_credentials", "Incorrect username or password."
        )

    now = timezone.now()
    max_attempts = int(getattr(settings, "MAX_FAILED_ATTEMPTS", MAX_FAILED_ATTEMPTS))
    lockout_minutes = int(getattr(settings, "LOCKOUT_MINUTES", LOCKOUT_MINUTES))

    if account.locked_until is not None:
        if account.locked_until > now:
            raise AuthenticationError(
                "locked",
                "This account is locked after too many failed attempts. Please try again later.",
            )
        Account.objects.filter(user_id=account.user_id).update(
            failed_attempts=0, locked_until=None
        )
        account.failed_attempts = 0
        account.locked_until = None

    if not account.check_password(password):
        locked_after = False
        with transaction.atomic():
            locked_row = (
                Account.objects.select_for_update()
                .filter(user_id=account.user_id)
                .first()
            )
            if locked_row is not None:
                locked_row.failed_attempts += 1
                if locked_row.failed_attempts >= max_attempts:
                    locked_row.locked_until = now + timedelta(minutes=lockout_minutes)
                    locked_after = True
                locked_row.save(update_fields=["failed_attempts", "locked_until"])
        if locked_after:
            raise AuthenticationError(
                "locked",
                "This account is locked after too many failed attempts. Please try again later.",
            )
        raise AuthenticationError(
            "invalid_credentials", "Incorrect username or password."
        )

    if not account.is_active:
        raise AuthenticationError("inactive", "Your account is inactive.")

    if account.account_status != AccountStatus.APPROVED:
        messages = {
            AccountStatus.DENIED: "Your account application has been denied.",
            AccountStatus.SUSPENDED: "Your account is suspended.",
            AccountStatus.PENDING: (
                "Your account is pending approval. Please wait for an administrator "
                "to review your registration."
            ),
        }
        raise AuthenticationError(
            account.account_status.lower(),
            messages.get(account.account_status, "Your account is not approved."),
        )

    if account.failed_attempts or account.locked_until is not None:
        Account.objects.filter(user_id=account.user_id).update(
            failed_attempts=0, locked_until=None
        )
        account.failed_attempts = 0
        account.locked_until = None
    return account


def complete_password_setup(
    user: Account, new_password: str, confirm_password: str
) -> Account:
    """Replace temporary credentials after validating password policy and setup state."""
    if not valid_password(new_password) or new_password != confirm_password:
        raise ValueError("Passwords must match and contain at least 7 characters.")

    now = timezone.now()
    with transaction.atomic():
        account = (
            Account.objects.select_for_update()
            .filter(user_id=user.user_id)
            .first()
        )
        if account is None or account.account_status != AccountStatus.APPROVED:
            raise ValueError("Account is unavailable for password setup or recovery.")
        if not account.must_change_password:
            raise ValueError("Password setup is no longer available.")
        if account.check_password(new_password):
            raise ValueError("Choose a password different from the temporary password.")
        account.set_password(new_password)
        account.must_change_password = False
        account.failed_attempts = 0
        account.locked_until = None
        account.save(
            update_fields=[
                "password",
                "must_change_password",
                "failed_attempts",
                "locked_until",
            ]
        )
        PasswordReset.objects.filter(user=account, used_at__isnull=True).update(
            used_at=now
        )
        _revoke_user_sessions(account.user_id)
    return account


# ---------------------------------------------------------------------------
# Registration & Account Provisioning
# ---------------------------------------------------------------------------


def register_voter(data: Mapping[str, Any], files: Sequence[Any]) -> Account:
    """Register a Pending Voter with address, profile request, 2 docs, and precinct."""
    errors: dict[str, str] = {}

    name = normalize_whitespace(str(data.get("name") or ""))
    if not name or len(name) > 255 or has_control_chars(name):
        errors["name"] = "Enter a valid full name."

    email = normalize_email(str(data.get("email") or ""))
    if not email or len(email) > 255 or not EMAIL_RE.fullmatch(email):
        errors["email"] = "Enter a valid email address."

    password = str(data.get("password") or "")
    confirm = data.get("confirm_password", data.get("confirmed_password"))
    if not valid_password(password) or (confirm is not None and password != str(confirm)):
        errors["password"] = "Passwords must match and contain at least 7 characters."

    try:
        phone = _validate_phone(data.get("phone"), required=False)
    except ValueError as exc:
        errors["phone"] = str(exc)
        phone = None

    try:
        carrier = _validate_carrier(data.get("carrier"), required=False)
    except ValueError as exc:
        errors["carrier"] = str(exc)
        carrier = "Other"

    try:
        dob = _validate_dob(data.get("dob"), required=False)
    except ValueError as exc:
        errors["dob"] = str(exc)
        dob = None

    street = normalize_whitespace(str(data.get("street") or data.get("address") or ""))
    if not street or len(street) > 255 or has_control_chars(street):
        errors["street"] = "Enter a valid street address."

    raw_zip = data.get("zip_code", data.get("zip"))
    try:
        zip_code, zip_plus4 = _validate_zip_pair(
            raw_zip, data.get("zip_plus4"), zip_required=False
        )
    except ValueError as exc:
        errors.update(exc.args[0])
        zip_code, zip_plus4 = None, None

    raw_city = data.get("city_id")
    city_id = parse_positive_int(raw_city)
    if raw_city not in (None, "") and city_id is None:
        errors["city_id"] = "Select a valid city."

    if errors:
        raise AccountValidationError(errors, HTTPStatus.BAD_REQUEST)

    staged = stage_documents(files)
    try:
        with transaction.atomic():
            _check_unique_contact(email=email, phone=phone)
            account = Account(
                email=email,
                name=name,
                phone=phone,
                carrier=carrier,
                dob=dob,
                role=AccountRole.VOTER,
                account_status=AccountStatus.PENDING,
                must_change_password=False,
                is_active=True,
            )
            account.set_password(password)
            account.save()

            Address.objects.create(
                user=account,
                city_id=city_id,
                street=street,
                zip_code=zip_code,
                zip_plus4=zip_plus4,
            )
            profile_request = ProfileRequest.objects.create(
                applicant=account,
                request_status=RequestStatus.PENDING,
            )
            IdentificationEvidence.objects.bulk_create(
                [
                    IdentificationEvidence(
                        request=profile_request,
                        document_type=doc.document_type,
                        document_reference=doc.document_reference,
                    )
                    for doc in staged
                ]
            )
            _assign_precinct(account.user_id, actor_user_id=account.user_id)
            AuditEvent.log(
                action=AuditAction.ACCOUNT_CREATED,
                actor_user_id=account.user_id,
                affected_user_id=account.user_id,
                table_name="account",
                row_id=account.user_id,
            )
        account.refresh_from_db()
    except IntegrityError:
        remove_documents(staged)
        raise AccountValidationError(
            {"email": "An account already uses this email or phone."},
            HTTPStatus.CONFLICT,
        ) from None
    except Exception:
        remove_documents(staged)
        raise
    return account


def create_managed_account(
    actor: Account, data: Mapping[str, Any]
) -> AccountCreationResult:
    """Create an Approved account with a temporary password and RBAC checks."""
    _require_manager(actor)

    role_name = str(data.get("role") or data.get("role_name") or "").strip()
    if role_name not in ALLOWED_ROLES:
        raise AccountValidationError({"role": "Select exactly one supported role."})
    _require_account_authority(actor, role_name)

    errors: dict[str, str] = {}
    name = normalize_whitespace(str(data.get("name") or ""))
    if not name or len(name) > 255 or has_control_chars(name):
        errors["name"] = "Name is required."

    email = normalize_email(str(data.get("email") or ""))
    if not email or len(email) > 255 or not EMAIL_RE.fullmatch(email):
        errors["email"] = "Enter a valid email address."

    try:
        phone = _validate_phone(data.get("phone"), required=True)
    except ValueError as exc:
        errors["phone"] = str(exc)
        phone = None

    try:
        carrier = _validate_carrier(data.get("carrier"), required=True)
    except ValueError as exc:
        errors["carrier"] = str(exc)
        carrier = "Other"

    try:
        dob = _validate_dob(data.get("dob"), required=True)
    except ValueError as exc:
        errors["dob"] = str(exc)
        dob = None

    street = normalize_whitespace(str(data.get("street") or data.get("address") or ""))
    if not street or len(street) > 255 or has_control_chars(street):
        errors["address"] = "Address is required."

    try:
        zip_code, zip_plus4 = _validate_zip_pair(
            data.get("zip_code", data.get("zip")), data.get("zip_plus4"), zip_required=True
        )
    except ValueError as exc:
        errors.update(exc.args[0])
        zip_code, zip_plus4 = None, None

    if errors:
        raise AccountValidationError(errors, HTTPStatus.BAD_REQUEST)

    temporary_password = secrets.token_urlsafe(24)
    try:
        with transaction.atomic():
            _check_unique_contact(email=email, phone=phone)
            account = Account(
                email=email,
                name=name,
                phone=phone,
                carrier=carrier,
                dob=dob,
                role=role_name,
                account_status=AccountStatus.APPROVED,
                must_change_password=True,
                is_active=True,
            )
            account.set_password(temporary_password)
            account.save()

            Address.objects.create(
                user=account,
                street=street,
                zip_code=zip_code,
                zip_plus4=zip_plus4,
            )
            if role_name == AccountRole.VOTER:
                _assign_precinct(account.user_id, actor_user_id=actor.user_id)
            AuditEvent.log(
                action=AuditAction.ACCOUNT_CREATED,
                actor_user_id=actor.user_id,
                affected_user_id=account.user_id,
                table_name="account",
                row_id=account.user_id,
            )
    except IntegrityError:
        raise AccountValidationError(
            {"email": "An account already uses this email or phone."},
            HTTPStatus.CONFLICT,
        ) from None

    account.refresh_from_db()
    if (
        account.account_status != AccountStatus.APPROVED
        or not account.must_change_password
    ):
        outcome: NotificationStatus = "superseded"
    else:
        outcome = _send_temp_credentials_notice(account, temporary_password)
    return AccountCreationResult(
        user_id=account.user_id, notification_status=outcome, account=account
    )


def resend_temp_credentials(
    actor: Account, target_user_id: int
) -> AccountCreationResult:
    """Reissue temporary setup credentials for an Approved account awaiting setup."""
    _require_manager(actor)
    target_user_id = _require_positive_int(target_user_id, "Select an existing account.")

    temporary_password = secrets.token_urlsafe(24)
    now = timezone.now()
    with transaction.atomic():
        target = (
            Account.objects.select_for_update()
            .filter(user_id=target_user_id)
            .first()
        )
        if (
            target is None
            or target.account_status != AccountStatus.APPROVED
            or not target.must_change_password
        ):
            raise ValueError(
                "Credential resend requires an Approved account awaiting password setup."
            )
        _require_account_authority(actor, target.role)
        target.set_password(temporary_password)
        target.failed_attempts = 0
        target.locked_until = None
        target.must_change_password = True
        target.save(
            update_fields=[
                "password",
                "failed_attempts",
                "locked_until",
                "must_change_password",
            ]
        )
        PasswordReset.objects.filter(user=target, used_at__isnull=True).update(
            used_at=now
        )
        _revoke_user_sessions(target.user_id)
        AuditEvent.log(
            action=AuditAction.CREDENTIAL_REISSUED,
            actor_user_id=actor.user_id,
            affected_user_id=target.user_id,
            table_name="account",
            row_id=target.user_id,
        )

    target.refresh_from_db()
    if (
        target.account_status != AccountStatus.APPROVED
        or not target.must_change_password
    ):
        outcome: NotificationStatus = "superseded"
    else:
        outcome = _send_temp_credentials_notice(target, temporary_password)
    return AccountCreationResult(
        user_id=target.user_id, notification_status=outcome, account=target
    )


# ---------------------------------------------------------------------------
# Role & Status Management
# ---------------------------------------------------------------------------


def change_role(actor: Account, target_user_id: int, new_role: str) -> bool:
    """Change a managed account's role while enforcing RBAC and last-admin guards."""
    normalized = str(new_role or "").strip()
    if normalized not in ALLOWED_ROLES:
        raise ValueError("Select exactly one supported role.")
    return _update_managed_account(actor, target_user_id, role=normalized)


def change_status(actor: Account, target_user_id: int, new_status: str) -> bool:
    """Approve (restore) or suspend an Approved/Suspended account."""
    normalized = str(new_status or "").strip()
    if normalized not in {AccountStatus.APPROVED, AccountStatus.SUSPENDED}:
        raise ValueError("Select Approved or Suspended.")
    return _update_managed_account(actor, target_user_id, account_status=normalized)


def _update_managed_account(
    actor: Account,
    target_user_id: int,
    *,
    role: str | None = None,
    account_status: str | None = None,
    must_change_password: bool | None = None,
) -> bool:
    _require_manager(actor)
    target_user_id = _require_positive_int(target_user_id, "Select an existing account.")

    changed_at = timezone.now()
    notice_kwargs: dict[str, Any] | None = None
    with transaction.atomic():
        target = (
            Account.objects.select_for_update()
            .filter(user_id=target_user_id)
            .first()
        )
        if target is None:
            raise ValueError("Account does not exist.")

        next_role = role if role is not None else target.role
        next_status = account_status if account_status is not None else target.account_status
        next_setup = (
            must_change_password
            if must_change_password is not None
            else target.must_change_password
        )

        _require_account_authority(actor, target.role, next_role)
        if target.account_status not in {
            AccountStatus.APPROVED,
            AccountStatus.SUSPENDED,
        }:
            raise PermissionError("Only Approved or Suspended accounts can be managed.")

        demoting_self = actor.user_id == target.user_id and (
            next_role != target.role
            or (
                target.account_status == AccountStatus.APPROVED
                and next_status == AccountStatus.SUSPENDED
            )
            or (not target.must_change_password and next_setup)
        )
        if demoting_self:
            raise PermissionError(
                "You cannot demote, suspend, or force password setup on your own account."
            )

        disables_admin = target.role == AccountRole.ADMINISTRATOR and (
            next_role != AccountRole.ADMINISTRATOR
            or (
                target.account_status == AccountStatus.APPROVED
                and next_status == AccountStatus.SUSPENDED
            )
            or (not target.must_change_password and next_setup)
        )
        if disables_admin:
            other_admin_exists = (
                Account.objects.filter(
                    role=AccountRole.ADMINISTRATOR,
                    account_status=AccountStatus.APPROVED,
                    must_change_password=False,
                )
                .exclude(user_id=target.user_id)
                .exists()
            )
            if not other_admin_exists:
                raise PermissionError(
                    "Another Approved Administrator with completed password setup is required."
                )

        if (
            next_role == target.role
            and next_status == target.account_status
            and next_setup == target.must_change_password
        ):
            return False

        update_fields: list[str] = []
        prop, prev_val, new_val = "account", "", ""
        if next_role != target.role:
            prev_val, new_val, prop = target.role, next_role, "role"
            target.role = next_role
            update_fields.append("role")
            AuditEvent.log(
                action=AuditAction.ROLE_CHANGED,
                actor_user_id=actor.user_id,
                affected_user_id=target.user_id,
                table_name="account",
                row_id=target.user_id,
                summary=f"{prev_val} -> {new_val}",
            )
        if next_status != target.account_status:
            prev_val, new_val, prop = target.account_status, next_status, "status"
            target.account_status = next_status
            update_fields.append("account_status")
            AuditEvent.log(
                action=AuditAction.STATUS_CHANGED,
                actor_user_id=actor.user_id,
                affected_user_id=target.user_id,
                table_name="account",
                row_id=target.user_id,
                summary=f"{prev_val} -> {new_val}",
            )
        if next_setup != target.must_change_password:
            target.must_change_password = next_setup
            update_fields.append("must_change_password")
            AuditEvent.log(
                action=AuditAction.ACCOUNT_UPDATED,
                actor_user_id=actor.user_id,
                affected_user_id=target.user_id,
                table_name="account",
                row_id=target.user_id,
            )

        target.save(update_fields=update_fields)
        _revoke_user_sessions(target.user_id)
        notice_kwargs = {
            "email": target.email,
            "property_name": prop,
            "previous_value": prev_val,
            "new_value": new_val,
            "account_status": next_status,
            "setup_required": next_setup,
            "changed_at": changed_at,
        }

    if notice_kwargs is not None:
        _send_change_notice(**notice_kwargs)
    return True


# ---------------------------------------------------------------------------
# Self-Service Profile Update
# ---------------------------------------------------------------------------


def update_own_profile(
    user: Account, section: str, data: Mapping[str, Any]
) -> Account:
    """Verify current password and update contact, address (+precinct), or password."""
    normalized_section = "account" if section == "contact" else section
    if normalized_section not in {"account", "address", "password"}:
        raise AccountValidationError(
            {"section": "Choose a profile section to edit."}, HTTPStatus.BAD_REQUEST
        )

    current_password = str(data.get("password") or data.get("current_password") or "")
    now = timezone.now()

    try:
        with transaction.atomic():
            account = (
                Account.objects.select_for_update()
                .filter(user_id=user.user_id)
                .first()
            )
            if account is None:
                raise AccountValidationError(
                    {"save": "Account not found."}, HTTPStatus.NOT_FOUND
                )
            if not account.check_password(current_password):
                raise AccountValidationError(
                    {"password": "Your password was incorrect."},
                    HTTPStatus.UNAUTHORIZED,
                )

            if normalized_section == "password":
                new_password = str(data.get("new_password") or "")
                confirm_password = str(
                    data.get("confirm_password", data.get("confirmed_password", "")) or ""
                )
                if not valid_password(new_password) or new_password != confirm_password:
                    raise AccountValidationError(
                        {
                            "new_password": (
                                "New passwords must match and contain at least 7 characters."
                            )
                        }
                    )
                account.set_password(new_password)
                account.failed_attempts = 0
                account.locked_until = None
                account.must_change_password = False
                account.save(
                    update_fields=[
                        "password",
                        "failed_attempts",
                        "locked_until",
                        "must_change_password",
                    ]
                )
                PasswordReset.objects.filter(user=account, used_at__isnull=True).update(
                    used_at=now
                )
                _revoke_user_sessions(account.user_id)

            elif normalized_section == "address":
                errors: dict[str, str] = {}
                street = normalize_whitespace(
                    str(data.get("street") or data.get("address") or "")
                )
                if not street or len(street) > 255 or has_control_chars(street):
                    errors["address"] = "Enter the new street address."
                try:
                    zip_code, zip_plus4 = _validate_zip_pair(
                        data.get("zip_code", data.get("zip")),
                        data.get("zip_plus4"),
                        zip_required=True,
                    )
                except ValueError as exc:
                    errors.update(exc.args[0])
                    zip_code, zip_plus4 = None, None
                raw_city = data.get("city_id")
                city_id = parse_positive_int(raw_city)
                if raw_city not in (None, "") and city_id is None:
                    errors["city_id"] = "Select a valid city."
                if errors:
                    raise AccountValidationError(errors)

                _snapshot_started()
                address = Address.objects.select_for_update().filter(user=account).first()
                if address is None:
                    Address.objects.create(
                        user=account,
                        city_id=city_id,
                        street=street,
                        zip_code=zip_code,
                        zip_plus4=zip_plus4,
                    )
                else:
                    changed = (address.street, address.zip_code, address.zip_plus4) != (
                        street,
                        zip_code,
                        zip_plus4,
                    )
                    address.street = street
                    address.zip_code = zip_code
                    address.zip_plus4 = zip_plus4
                    if "city_id" in data:
                        address.city_id = city_id
                    if changed:
                        address.verified = False
                    address.save()
                _assign_precinct(account.user_id, actor_user_id=account.user_id)

            else:
                errors = {}
                email = account.email
                if "email" in data:
                    email = normalize_email(str(data.get("email") or ""))
                    if not email or len(email) > 255 or not EMAIL_RE.fullmatch(email):
                        errors["email"] = "Enter a valid email address."
                phone = account.phone
                if "phone" in data:
                    try:
                        phone = _validate_phone(data.get("phone"), required=False)
                    except ValueError as exc:
                        errors["phone"] = str(exc)
                carrier = account.carrier
                if "carrier" in data:
                    try:
                        carrier = _validate_carrier(data.get("carrier"), required=False)
                    except ValueError as exc:
                        errors["carrier"] = str(exc)
                if errors:
                    raise AccountValidationError(errors)

                _check_unique_contact(
                    email=email, phone=phone, exclude_user_id=account.user_id
                )
                account.email = email
                account.phone = phone
                account.carrier = carrier
                account.save(update_fields=["email", "phone", "carrier"])
    except IntegrityError:
        raise AccountValidationError(
            {"save": "An account already uses this email or phone."},
            HTTPStatus.CONFLICT,
        ) from None

    account.refresh_from_db()
    return account


# ---------------------------------------------------------------------------
# Password Recovery
# ---------------------------------------------------------------------------


def start_recovery(identifier: str) -> str:
    """Issue a 6-digit recovery code + cookie token for an Approved account."""
    raw = (identifier or "").strip()
    is_email = "@" in raw
    if is_email:
        normalized = normalize_email(raw)
        if not EMAIL_RE.fullmatch(normalized):
            raise ValueError("Enter a valid email address or a 10-digit phone number.")
        account = Account.objects.filter(email=normalized).first()
    else:
        digits = normalize_phone(raw)
        if not _PHONE_TEXT_RE.fullmatch(raw) or not digits or not PHONE_10_RE.fullmatch(digits):
            raise ValueError("Enter a valid email address or a 10-digit phone number.")
        account = Account.objects.filter(phone=digits).first()

    if account is None or account.account_status != AccountStatus.APPROVED:
        raise ValueError("Unable to start recovery for these account details.")

    if not is_email and (
        not account.phone or not CARRIER_DOMAINS.get(account.carrier)
    ):
        raise ValueError("Unable to start recovery for these account details.")

    code = "".join(secrets.choice("0123456789") for _ in range(6))
    token = secrets.token_urlsafe(32)
    expires_at = timezone.now() + timedelta(minutes=RECOVERY_EXPIRY_MINUTES)

    PasswordReset.objects.create(
        user=account,
        code_hash=_hash_token(code),
        token_hash=_hash_token(token),
        expires_at=expires_at,
    )

    subject = "Password Recovery"
    body = (
        "You requested a password change. "
        f"Please enter the code to reset your password: {code}"
    )
    if is_email:
        send_email_safe(account.email, subject, body)
    else:
        assert account.phone is not None
        send_sms_safe(account.phone, account.carrier, subject, body)
    return token


def verify_recovery_code(token: str | None, code: str) -> None:
    """Verify 6-digit recovery code in constant time, tracking up to 5 attempts."""
    if not token:
        raise ValueError("Recovery cookie required.")
    now = timezone.now()
    max_attempts = int(getattr(settings, "MAX_RECOVERY_ATTEMPTS", MAX_RECOVERY_ATTEMPTS))
    submitted_code = (code or "").strip()
    token_digest = _hash_token(token)

    matched = False
    session_missing = False
    with transaction.atomic():
        reset = (
            PasswordReset.objects.select_for_update()
            .filter(
                token_hash=token_digest,
                used_at__isnull=True,
                expires_at__gt=now,
                attempts__lt=max_attempts,
            )
            .first()
        )
        if reset is None:
            session_missing = True
        else:
            matched = bool(CODE_6_RE.fullmatch(submitted_code)) and hmac.compare_digest(
                reset.code_hash, _hash_token(submitted_code)
            )
            if matched:
                reset.verified_at = now
                reset.save(update_fields=["verified_at"])
            else:
                reset.verified_at = None
                reset.attempts = F("attempts") + 1
                reset.save(update_fields=["verified_at", "attempts"])

    if session_missing:
        raise ValueError("Recovery session is invalid, expired, or unverified.")
    if not matched:
        raise ValueError("Invalid recovery code.")


def reset_password_from_recovery(
    token: str | None, new_password: str, confirm_password: str
) -> Account:
    """Reset password from a verified recovery session and revoke all access."""
    if not valid_password(new_password) or new_password != confirm_password:
        raise ValueError("Passwords must match and contain at least 7 characters.")
    if not token:
        raise ValueError("Recovery cookie required.")

    now = timezone.now()
    max_attempts = int(getattr(settings, "MAX_RECOVERY_ATTEMPTS", MAX_RECOVERY_ATTEMPTS))
    token_digest = _hash_token(token)

    with transaction.atomic():
        reset = (
            PasswordReset.objects.select_for_update()
            .filter(
                token_hash=token_digest,
                used_at__isnull=True,
                verified_at__isnull=False,
                expires_at__gt=now,
                attempts__lt=max_attempts,
            )
            .first()
        )
        if reset is None:
            raise ValueError("Recovery session is invalid, expired, or unverified.")
        account = (
            Account.objects.select_for_update()
            .filter(user_id=reset.user_id)
            .first()
        )
        if account is None or account.account_status != AccountStatus.APPROVED:
            raise ValueError("Account is unavailable for password setup or recovery.")

        account.set_password(new_password)
        account.failed_attempts = 0
        account.locked_until = None
        account.must_change_password = False
        account.save(
            update_fields=[
                "password",
                "failed_attempts",
                "locked_until",
                "must_change_password",
            ]
        )
        PasswordReset.objects.filter(user=account, used_at__isnull=True).update(
            used_at=now
        )
        _revoke_user_sessions(account.user_id)
    return account


# ---------------------------------------------------------------------------
# Profile Request Review
# ---------------------------------------------------------------------------


def decide_profile_request(
    actor: Account, request_id: int, decision: str, notes: str = ""
) -> ProfileRequest:
    """Atomically approve or deny a Pending Voter ProfileRequest."""
    _require_manager(actor)
    if decision not in {"Approve", "Deny"}:
        raise ValueError("Select Approve or Deny.")
    request_id = _require_positive_int(request_id, "Select a valid request.")

    denial_notes = (notes or "").strip() if decision == "Deny" else ""
    target_status = (
        RequestStatus.APPROVED if decision == "Approve" else RequestStatus.DENIED
    )
    now = timezone.now()

    with transaction.atomic():
        profile_request = (
            ProfileRequest.objects.select_for_update()
            .filter(request_id=request_id)
            .first()
        )
        if profile_request is None:
            raise ValueError("Request not found.")
        applicant = (
            Account.objects.select_for_update()
            .filter(user_id=profile_request.applicant_id)
            .first()
        )
        if applicant is None:
            raise ValueError("Request not found.")
        if applicant.role != AccountRole.VOTER:
            raise PermissionError("Only Voter applications may be decided.")
        if (
            profile_request.request_status != RequestStatus.PENDING
            or applicant.account_status != AccountStatus.PENDING
        ):
            raise ReviewConflict("This request has already been processed.")

        if decision == "Approve":
            evidences = list(
                profile_request.evidences.order_by("evidence_id")
            )
            if len(evidences) != 2:
                raise ValueError("Approval requires exactly two usable documents.")
            try:
                for evidence in evidences:
                    read_document(
                        evidence.document_reference, evidence.document_type
                    )
            except (OSError, ValueError):
                logger.exception(
                    "Approval evidence read failed: request_id=%s", request_id
                )
                raise ValueError(
                    "Approval requires exactly two usable documents."
                ) from None

        profile_request.request_status = target_status
        profile_request.reviewer = actor
        profile_request.reviewed_at = now
        profile_request.decision_notes = denial_notes or None
        profile_request.save(
            update_fields=[
                "request_status",
                "reviewer",
                "reviewed_at",
                "decision_notes",
            ]
        )

        applicant.account_status = target_status
        applicant.save(update_fields=["account_status"])

        if decision == "Approve":
            IdentificationEvidence.objects.filter(request=profile_request).update(
                verification_result="Verified",
                verified_by=actor,
                verified_at=now,
            )

        _revoke_user_sessions(applicant.user_id)
        AuditEvent.log(
            action=(
                AuditAction.APPROVAL
                if decision == "Approve"
                else AuditAction.DENIAL
            ),
            actor_user_id=actor.user_id,
            affected_user_id=applicant.user_id,
            request_id=profile_request.request_id,
            table_name="profile_request",
            row_id=profile_request.request_id,
        )

    reason = f"\nReason: {denial_notes}\n" if denial_notes else ""
    outcome_word = target_status.lower()
    body = f"Your Elections Center Voter application has been {outcome_word}.\n{reason}"
    if decision == "Approve":
        body += "You may now sign in to Elections Center.\n"
    sent = send_email_safe(
        applicant.email,
        f"Your Voter application has been {outcome_word}",
        body,
    )
    notification_outcome = "sent" if sent else "failed"
    ProfileRequest.objects.filter(request_id=profile_request.request_id).update(
        notification_outcome=notification_outcome
    )
    profile_request.notification_outcome = notification_outcome
    return profile_request


# ---------------------------------------------------------------------------
# Voter Search & Role-Differentiated Voter Profile
# ---------------------------------------------------------------------------

_VOTER_SORT_FIELDS: dict[str, tuple[str, bool]] = {
    "voter_id": ("user_id", False),
    "name": ("name", False),
    "zip": ("address__zip_code", True),
    "precinct": ("precinct__precinct_name", True),
    "status": ("account_status", False),
}

_PROFILE_ALLOWLIST: dict[str, tuple[str, ...]] = {
    AccountRole.ADMINISTRATOR: (
        "voter_id",
        "name",
        "dob",
        "age",
        "address",
        "county",
        "precinct",
        "status",
        "email",
        "phone",
        "carrier",
    ),
    AccountRole.POLL_MANAGER: (
        "voter_id",
        "name",
        "age",
        "address",
        "county",
        "precinct",
        "status",
    ),
}

_PROFILE_LABELS: dict[str, str] = {
    "voter_id": "Voter ID",
    "name": "Name",
    "dob": "Date of birth",
    "age": "Age",
    "address": "Primary residential address",
    "county": "County",
    "precinct": "Precinct",
    "status": "Registration status",
    "email": "Email address",
    "phone": "Phone number",
    "carrier": "Phone carrier",
}


def _years_before(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year - years)
    except ValueError:
        return day.replace(year=day.year - years, day=28)


def _age_on(dob: date, today: date) -> int:
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


def _format_profile_phone(phone: str | None) -> str:
    if phone and len(phone) == 10 and phone.isdigit():
        return f"({phone[:3]}) {phone[3:6]}-{phone[6:]}"
    return phone or ""


def _validate_geography_hierarchy(
    parsed: dict[str, int], errors: dict[str, str]
) -> None:
    """Validate selected geography units exist and match selected ancestors."""
    try:
        from geography.models import City, County, Precinct, State
    except ImportError:
        return

    state_id = parsed.get("state_id")
    county_id = parsed.get("county_id")
    city_id = parsed.get("city_id")
    precinct_id = parsed.get("precinct_id")

    if state_id is not None and not State.objects.filter(state_id=state_id).exists():
        errors["state_id"] = "The selected state no longer exists"

    if county_id is not None:
        county = County.objects.filter(county_id=county_id).first()
        if county is None:
            errors["county_id"] = "The selected county no longer exists"
        elif state_id is not None and county.state_id != state_id:
            errors["county_id"] = "The selected county is not in the selected state"

    if city_id is not None:
        city = City.objects.select_related("county").filter(city_id=city_id).first()
        if city is None:
            errors["city_id"] = "The selected city no longer exists"
        elif county_id is not None and city.county_id != county_id:
            errors["city_id"] = "The selected city is not in the selected county"
        elif state_id is not None and city.county.state_id != state_id:
            errors["city_id"] = "The selected city is not in the selected state"

    if precinct_id is not None:
        precinct = (
            Precinct.objects.select_related("city__county")
            .filter(precinct_id=precinct_id)
            .first()
        )
        if precinct is None:
            errors["precinct_id"] = "The selected precinct no longer exists"
        elif city_id is not None and precinct.city_id != city_id:
            errors["precinct_id"] = "The selected precinct is not in the selected city"
        elif county_id is not None and precinct.city.county_id != county_id:
            errors["precinct_id"] = (
                "The selected precinct is not in the selected county"
            )
        elif state_id is not None and precinct.city.county.state_id != state_id:
            errors["precinct_id"] = "The selected precinct is not in the selected state"


def search_voters(actor: Account, params: Mapping[str, Any]) -> VoterPage:
    """Search Voters with validated filters, sorting, 50/page pagination, and search audit."""
    _require_manager(actor)

    errors: dict[str, str] = {}
    criteria: dict[str, Any] = {}
    geo_ids: dict[str, int] = {}

    raw_name = str(params.get("name") or "").strip()
    if raw_name:
        normalized_name = normalize_whitespace(raw_name)
        if len(normalized_name) > 255:
            errors["name"] = "Name must be at most 255 characters"
        else:
            criteria["name"] = normalized_name

    raw_voter_id = str(params.get("voter_id") or "").strip()
    if raw_voter_id:
        vid = parse_positive_int(raw_voter_id)
        if vid is None:
            errors["voter_id"] = "Voter ID must be a positive whole number"
        else:
            criteria["voter_id"] = vid

    for key, label in (("min_age", "Minimum age"), ("max_age", "Maximum age")):
        raw_age = str(params.get(key) or "").strip()
        if raw_age:
            if not (raw_age.isascii() and raw_age.isdecimal()) or not (
                0 <= int(raw_age) <= MAX_SEARCH_AGE
            ):
                errors[key] = f"{label} must be a whole number from 0 to {MAX_SEARCH_AGE}"
            else:
                criteria[key] = int(raw_age)

    if (
        "min_age" in criteria
        and "max_age" in criteria
        and criteria["min_age"] > criteria["max_age"]
    ):
        errors["max_age"] = "Maximum age must be at least the minimum age"

    for level in ("state", "county", "city", "precinct"):
        key = f"{level}_id"
        raw_id = str(params.get(key) or "").strip()
        if raw_id:
            unit_id = parse_positive_int(raw_id)
            if unit_id is None:
                errors[key] = f"Select a {level} from the list"
            else:
                criteria[key] = unit_id
                geo_ids[key] = unit_id

    raw_zip = str(params.get("zip") or "").strip()
    if raw_zip:
        if not ZIP_RE.fullmatch(raw_zip):
            errors["zip"] = "ZIP code must be exactly five digits"
        else:
            criteria["zip"] = raw_zip

    raw_status = str(params.get("status") or "").strip()
    if raw_status:
        normalized_status = raw_status.title()
        if normalized_status not in ALLOWED_STATUSES:
            errors["status"] = "Select a registration status from the list"
        else:
            criteria["status"] = normalized_status

    _validate_geography_hierarchy(geo_ids, errors)

    raw_page = str(params.get("page") or "").strip()
    page = 1
    if raw_page:
        if (
            not (raw_page.isascii() and raw_page.isdecimal())
            or not (1 <= int(raw_page) <= MAX_PAGE)
        ):
            errors["page"] = "Invalid page number"
        else:
            page = int(raw_page)

    if errors:
        raise AccountValidationError(errors, HTTPStatus.BAD_REQUEST)

    sort_raw = str(params.get("sort") or "").strip()
    sort = sort_raw if sort_raw in _VOTER_SORT_FIELDS else "name"
    dir_raw = str(params.get("dir", params.get("direction", "")) or "").strip().lower()
    direction = dir_raw if dir_raw in {"asc", "desc"} else "asc"

    qs = Account.objects.select_related("address", "precinct").filter(
        role=AccountRole.VOTER
    )
    today = timezone.now().date()
    if "name" in criteria:
        qs = qs.filter(name__icontains=criteria["name"])
    if "voter_id" in criteria:
        qs = qs.filter(user_id=criteria["voter_id"])
    if "min_age" in criteria:
        qs = qs.filter(dob__lte=_years_before(today, criteria["min_age"]))
    if "max_age" in criteria:
        qs = qs.filter(dob__gt=_years_before(today, criteria["max_age"] + 1))
    if "state_id" in criteria:
        qs = qs.filter(address__city__county__state_id=criteria["state_id"])
    if "county_id" in criteria:
        qs = qs.filter(address__city__county_id=criteria["county_id"])
    if "city_id" in criteria:
        qs = qs.filter(address__city_id=criteria["city_id"])
    if "zip" in criteria:
        qs = qs.filter(address__zip_code=criteria["zip"])
    if "precinct_id" in criteria:
        qs = qs.filter(precinct_id=criteria["precinct_id"])
    if "status" in criteria:
        qs = qs.filter(account_status=criteria["status"])

    field_expr, is_nullable = _VOTER_SORT_FIELDS[sort]
    order_terms: list[Any] = []
    if is_nullable:
        null_order = F(field_expr).asc(nulls_last=True) if direction == "asc" else F(field_expr).desc(nulls_last=True)
        order_terms.append(null_order)
    else:
        order_terms.append(field_expr if direction == "asc" else f"-{field_expr}")
    if sort != "voter_id":
        order_terms.append("user_id" if direction == "asc" else "-user_id")
    qs = qs.order_by(*order_terms)

    paginator = Paginator(qs, VOTER_SEARCH_PAGE_SIZE)
    clamped_page = max(1, min(page, paginator.num_pages))
    page_obj = paginator.page(clamped_page)

    voters = [
        VoterSummary(
            voter_id=acct.user_id,
            name=acct.name,
            zip=acct.address.zip_code if hasattr(acct, "address") else None,
            precinct=acct.precinct.precinct_name if acct.precinct is not None else None,
            status=acct.account_status,
        )
        for acct in page_obj.object_list
    ]

    criteria_params = {k: str(v) for k, v in criteria.items()}
    criteria_json = json.dumps(criteria_params, sort_keys=True, separators=(",", ":"))
    AuditEvent.log_search(
        actor_user_id=actor.user_id,
        criteria_json=criteria_json,
        result_count=paginator.count,
    )

    return VoterPage(
        voters=voters,
        total=paginator.count,
        page=clamped_page,
        page_size=VOTER_SEARCH_PAGE_SIZE,
        sort=sort,
        direction=direction,
    )


def get_voter_profile(actor: Account, user_id: int) -> dict[str, Any] | None:
    """Return role-differentiated voter profile details; never loads ID evidence."""
    _require_manager(actor)
    allowed = _PROFILE_ALLOWLIST.get(actor.role)
    if allowed is None:
        raise PermissionError(f"Role may not view voter profiles: {actor.role!r}")
    user_id = _require_positive_int(user_id, "Invalid voter ID.")

    voter = (
        Account.objects.select_related("address__city__county__state", "precinct")
        .filter(role=AccountRole.VOTER, user_id=user_id)
        .first()
    )
    if voter is None:
        return None

    address = getattr(voter, "address", None)
    city = address.city if address is not None else None
    county = city.county if city is not None else None
    state = county.state if county is not None else None

    zip_text = (address.zip_code or "") if address is not None else ""
    if zip_text and address is not None and address.zip_plus4:
        zip_text = f"{zip_text}-{address.zip_plus4}"
    place = ", ".join(
        part
        for part in (
            city.city_name if city is not None else "",
            state.state_code if state is not None else "",
        )
        if part
    )
    last_line = " ".join(part for part in (place, zip_text) if part)
    formatted_address = "\n".join(
        part
        for part in (address.street if address is not None else "", last_line)
        if part
    )

    today = timezone.now().date()
    raw_values: dict[str, Any] = {
        "voter_id": voter.user_id,
        "name": voter.name,
        "dob": voter.dob.isoformat() if voter.dob else None,
        "age": _age_on(voter.dob, today) if voter.dob else None,
        "address": formatted_address,
        "county": county.county_name if county is not None else None,
        "precinct": voter.precinct.precinct_name if voter.precinct is not None else None,
        "status": voter.account_status,
        "email": voter.email,
        "phone": _format_profile_phone(voter.phone) or None,
        "carrier": voter.carrier,
    }

    result: dict[str, Any] = {key: raw_values[key] for key in allowed}
    result["fields"] = [
        ProfileField(
            label=_PROFILE_LABELS[key],
            value=str(raw_values[key]) if raw_values[key] not in (None, "") else "Not provided",
        )
        for key in allowed
    ]
    return result


# ---------------------------------------------------------------------------
# Account Management Listing
# ---------------------------------------------------------------------------


def _parse_filter_day(value: str, *, end_exclusive: bool = False) -> datetime:
    if not _DATE_RE.fullmatch(value):
        raise ValueError("Use YYYY-MM-DD.")
    day = date.fromisoformat(value)
    if end_exclusive:
        day += timedelta(days=1)
    return datetime.combine(day, time.min, tzinfo=UTC)


def list_accounts_for_management(
    actor: Account, params: Mapping[str, Any]
) -> AccountManagementPage:
    """List accounts ordered by user_id with validated filters and 25/page pagination."""
    _require_manager(actor)

    q = str(params.get("q") or "").strip()
    role = str(params.get("role") or "").strip()
    status = str(params.get("status") or "").strip()
    zip_code = str(params.get("zip_code") or params.get("zip") or "").strip()
    start_date = str(params.get("start_date") or "").strip()
    end_date = str(params.get("end_date") or "").strip()
    raw_page = str(params.get("page") or "1").strip()

    errors: dict[str, str] = {}
    if len(q) > 255:
        errors["q"] = "Search must be at most 255 characters."
    if role and role not in ALLOWED_ROLES:
        errors["role"] = "Select a supported role."
    if status and status not in ALLOWED_STATUSES:
        errors["status"] = "Select a supported account status."
    if zip_code and not ZIP_RE.fullmatch(zip_code):
        errors["zip_code"] = "Enter exactly five ZIP digits."

    start_dt: datetime | None = None
    end_dt: datetime | None = None
    if start_date:
        try:
            start_dt = _parse_filter_day(start_date)
        except (ValueError, OverflowError):
            errors["start_date"] = "Enter a valid date in YYYY-MM-DD format."
    if end_date:
        try:
            end_dt = _parse_filter_day(end_date, end_exclusive=True)
        except (ValueError, OverflowError):
            errors["end_date"] = "Enter a valid date in YYYY-MM-DD format."
    if (
        start_date
        and end_date
        and "start_date" not in errors
        and "end_date" not in errors
        and start_date > end_date
    ):
        errors["end_date"] = "End date must be on or after start date."

    page = parse_positive_int(raw_page)
    if page is None:
        errors["page"] = "Page must be a positive integer."

    if errors:
        raise AccountValidationError(errors, HTTPStatus.BAD_REQUEST)

    qs = Account.objects.select_related(
        "precinct", "address", "profile_request"
    ).order_by("user_id")

    if q:
        q_filter = Q(name__icontains=q) | Q(email__icontains=q)
        maybe_id = parse_positive_int(q)
        if maybe_id is not None and q.isascii() and q.isdecimal():
            q_filter |= Q(user_id=maybe_id)
        qs = qs.filter(q_filter)
    if role:
        qs = qs.filter(role=role)
    if status:
        qs = qs.filter(account_status=status)
    if zip_code:
        qs = qs.filter(address__zip_code=zip_code)
    if start_dt is not None or end_dt is not None:
        qs = qs.filter(
            account_status=AccountStatus.PENDING,
            profile_request__request_status=RequestStatus.PENDING,
        )
        if start_dt is not None:
            qs = qs.filter(profile_request__submitted_at__gte=start_dt)
        if end_dt is not None:
            qs = qs.filter(profile_request__submitted_at__lt=end_dt)

    paginator = Paginator(qs, ACCOUNT_MANAGEMENT_PAGE_SIZE)
    assert page is not None
    clamped_page = max(1, min(page, paginator.num_pages))
    page_obj = paginator.page(clamped_page)
    return AccountManagementPage(
        accounts=list(page_obj.object_list),
        total=paginator.count,
        page=clamped_page,
        page_size=ACCOUNT_MANAGEMENT_PAGE_SIZE,
    )
