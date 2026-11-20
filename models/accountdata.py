"""The account table, with its related user_record available by user_id."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

import mysql.connector

from models.account_errors import duplicate_account_field
from services.logger import get_logger
from models.account_change_policy import require_account_change
from models.addressdata import AddressData
from models.auditdata import AuditAction, AuditData, notify_after_commit
from models.sessiondata import SessionData
from models.dbservice import DBService, Params
from models.userdata import UserData
from models.profile_review import ReviewRequest
from services.security.submissionValidation import (
    normalize_account_status,
    normalize_email,
    normalize_phone,
    normalize_role,
)

if TYPE_CHECKING:
    from services.internal.documentStorage import StoredDocument

logger = get_logger(__name__)
_ACCOUNT_COLUMNS = (
    "a.user_id, r.role_name, a.account_status, a.must_change_password, "
    "a.failed_attempts, a.locked_until, a.precinct_id"
)
_SELECT_ACCOUNT_WITH_USER = (
    f"SELECT {_ACCOUNT_COLUMNS}, "
    "ur.record_id, ur.email, ur.phone, ur.carrier, ur.password_hash, ur.name, ur.dob "
    "FROM account AS a "
    "JOIN role AS r ON r.role_id = a.role_id "
    "LEFT JOIN user_record AS ur ON ur.user_id = a.user_id"
)
_USER_RECORD_FIELDS = ("email", "phone", "carrier", "password_hash", "name", "dob")

_LOCKOUT_MINUTES = int(os.getenv("LOCKOUT_MINUTES", "15"))
_MAX_FAILED_ATTEMPTS = int(os.getenv("MAX_FAILED_ATTEMPTS", "3"))


@dataclass
class AccountData:
    """Account reads, creation, and authorized changes through DBService."""

    user_id: int | None = None
    role_name: str = "Voter"
    account_status: str = "Approved"
    must_change_password: bool = False
    failed_attempts: int = 0
    locked_until: datetime | None = None
    precinct_id: int | None = None
    user_record: UserData | None = None

    def __post_init__(self) -> None:
        self.role_name = normalize_role(self.role_name) or ""
        self.account_status = normalize_account_status(self.account_status) or ""
        self.failed_attempts = self.failed_attempts or 0
        self.must_change_password = bool(self.must_change_password)

    @staticmethod
    def get_by_id(user_id: int) -> "AccountData | None":
        """Read one account and its user record."""
        return AccountData._get_account(
            f"{_SELECT_ACCOUNT_WITH_USER} WHERE a.user_id = %s",
            (user_id,),
        )

    @staticmethod
    def get_by_email(email: str) -> "AccountData | None":
        return AccountData._get_account(
            f"{_SELECT_ACCOUNT_WITH_USER} WHERE ur.email = %s",
            (normalize_email(email),),
        )

    @staticmethod
    def get_by_phone(phone: str) -> "AccountData | None":
        digits = normalize_phone(phone)
        if not digits:
            return None
        return AccountData._get_account(
            f"{_SELECT_ACCOUNT_WITH_USER} WHERE ur.phone = %s",
            (digits,),
        )

    @staticmethod
    def create(
        email: str,
        password_hash: str,
        name: str = "",
        phone: str | None = None,
        carrier: str | None = None,
        address: str | None = None,
        dob: str | None = None,
        *,
        role_name: str = "Voter",
        account_status: str = "Approved",
        zip_code: str | None = None,
        session_token: str | None = None,
        notify: Callable[[], None] | None = None,
        must_change_password: bool = False,
        raise_duplicate_errors: bool = False,
        documents: list[StoredDocument] | None = None,
    ) -> "AccountData | None":
        """Create account records, then audit and notify."""
        record = UserData(
            email=email,
            password_hash=password_hash,
            name=name,
            phone=phone,
            carrier=carrier,
            dob=dob,
        )
        account = AccountData(
            user_record=record,
            role_name=role_name,
            account_status=account_status,
            must_change_password=must_change_password,
        )
        account._require_creation_authority(session_token)
        try:
            user_id, actor_user_id = account._save_creation(
                record, address, zip_code, session_token, documents
            )
        except mysql.connector.IntegrityError as error:
            logger.warning(
                "Account creation rejected by database integrity constraint: error_code=%s",
                error.errno,
            )
            if account.user_id is not None:
                account.remove()
            if not raise_duplicate_errors:
                return None
            duplicate_error = duplicate_account_field(error)
            if duplicate_error is not None:
                raise duplicate_error from None
            raise
        AuditData.create(
            actor_user_id=actor_user_id,
            affected_user_id=user_id,
            action=AuditAction.ACCOUNT_CREATED,
        )
        notify_after_commit(notify, [user_id])
        return account

    def update(
        self,
        *,
        session_token: str | None = None,
        decision: AuditAction | None = None,
        notify: Callable[[], None] | None = None,
        address: str | None = None,
        zip_code: str | None = None,
    ) -> bool:
        """Authorize and save account changes, then audit and notify after commit.

        None preserves the address; a nonempty string saves it; "" removes it.
        """
        user_id = self._require_saved_account()
        if decision is not None:
            raise PermissionError("Decide applications through their profile request")
        actor_user_id, actions = self._save_account_update(
            user_id, session_token, address, zip_code
        )
        for action in actions:
            AuditData.create(
                actor_user_id=actor_user_id, affected_user_id=user_id, action=action
            )
        if actions:
            notify_after_commit(notify, [user_id])
        return bool(actions)

    def remove(self) -> None:
        DBService.execute(
            "DELETE FROM account WHERE user_id = %s", (_require_user_id(self.user_id),)
        )

    def record_failed_login(
        self,
        max_attempts: int = _MAX_FAILED_ATTEMPTS,
        lockout_minutes: int = _LOCKOUT_MINUTES,
    ) -> datetime | None:
        DBService.execute(
            "UPDATE account SET locked_until = IF(failed_attempts + 1 >= %s, "
            "UTC_TIMESTAMP() + INTERVAL %s MINUTE, locked_until), "
            "failed_attempts = failed_attempts + 1 WHERE user_id = %s",
            (max_attempts, lockout_minutes, self.user_id),
        )
        row = DBService.get_row(
            "SELECT failed_attempts, locked_until FROM account WHERE user_id = %s",
            (self.user_id,),
        )
        if row is not None:
            self.failed_attempts, self.locked_until = (
                row["failed_attempts"],
                row["locked_until"],
            )
        return self.locked_until

    @staticmethod
    def reset_login_state(user_id: int) -> None:
        DBService.execute(
            "UPDATE account SET failed_attempts = 0, locked_until = NULL, "
            "must_change_password = FALSE WHERE user_id = %s",
            (user_id,),
        )

    def clear_failed_logins(self) -> None:
        DBService.execute(
            "UPDATE account SET failed_attempts = 0, locked_until = NULL WHERE user_id = %s",
            (self.user_id,),
        )
        self.failed_attempts, self.locked_until = 0, None

    @staticmethod
    def _get_account(query: str, parameters: Params) -> "AccountData | None":
        """Fetch one account, separating joined user fields for the nested model."""
        row = DBService.get_row(query, parameters)
        if row is None:
            return None
        account_fields = row.copy()
        record_id = account_fields.pop("record_id", None)
        record_fields = {name: account_fields.pop(name) for name in _USER_RECORD_FIELDS}
        account = AccountData(**account_fields)
        if record_id is not None:
            account.user_record = UserData(
                user_id=account.user_id, record_id=record_id, **record_fields
            )
        return account

    def _require_creation_authority(self, session_token: str | None) -> None:
        if session_token is None and (
            self.role_name != "Voter" or self.must_change_password
        ):
            raise PermissionError(
                "An administrator session is required to create privileged accounts"
            )

    def _save_creation(
        self,
        record: UserData,
        address: str | None,
        zip_code: str | None,
        session_token: str | None,
        documents: list[StoredDocument] | None,
    ) -> tuple[int, int]:
        """Save account records and return target/actor IDs for auditing."""
        if documents is not None and (
            len(documents) != 2
            or self.role_name != "Voter"
            or self.account_status != "Pending"
        ):
            raise ValueError("Pending Voter requires exactly two documents")
        actor_user_id = (
            AuditData.resolve_actor(session_token)
            if session_token is not None
            else None
        )
        user_id = self._insert_creation_records(record, address, zip_code, documents)
        return user_id, user_id if actor_user_id is None else actor_user_id

    def _insert_creation_records(
        self,
        record: UserData,
        address: str | None,
        zip_code: str | None,
        documents: list[StoredDocument] | None = None,
    ) -> int:
        user_id = self._insert()
        self.user_record = UserData.create(
            user_id,
            record.email,
            record.password_hash,
            record.name,
            record.phone,
            record.carrier,
            record.dob,
        )
        if address:
            AddressData.create(user_id, address, zip_code)
        if self.account_status == "Pending":
            request_id = ReviewRequest.create(user_id)
            for document in documents or []:
                DBService.execute(
                    "INSERT INTO identification_evidence "
                    "(request_id, document_type, document_reference) VALUES (%s, %s, %s)",
                    (request_id, document.document_type, document.document_reference),
                )
        return user_id

    def _insert(self) -> int:
        # Use an explicit ID because execute() returns only a row count.
        # Include audit history so deleted account identities are never reused.
        next_account = DBService.get_row(
            "SELECT GREATEST("
            "COALESCE((SELECT MAX(user_id) FROM account), 0), "
            "COALESCE((SELECT MAX(actor_user_id) FROM audit_event), 0), "
            "COALESCE((SELECT MAX(affected_user_id) FROM audit_event), 0)) + 1 AS user_id"
        )
        if next_account is None:
            raise RuntimeError("Account creation returned no account identifier")
        user_id = _require_user_id(next_account["user_id"])
        changed = DBService.execute(
            "INSERT INTO account (user_id, role_id, account_status, must_change_password, failed_attempts, locked_until) "
            "SELECT %s, role_id, %s, %s, 0, NULL FROM role WHERE role_name = %s",
            (user_id, self.account_status, self.must_change_password, self.role_name),
        )
        if changed != 1:
            raise ValueError("Account role does not exist")
        self.user_id = user_id
        return user_id

    def _update(self) -> None:
        DBService.execute(
            "UPDATE account SET role_id = (SELECT role_id FROM role WHERE role_name = %s), "
            "failed_attempts = %s, locked_until = %s, account_status = %s, "
            "must_change_password = %s, precinct_id = %s WHERE user_id = %s",
            (
                self.role_name,
                self.failed_attempts,
                self.locked_until,
                self.account_status,
                self.must_change_password,
                self.precinct_id,
                self.user_id,
            ),
        )

    def _require_saved_account(self) -> int:
        user_id = _require_user_id(self.user_id)
        if self.user_record is not None and self.user_record.user_id != user_id:
            raise ValueError("Invalid or unrelated user record")
        return user_id

    def _changed_actions(self, previous: "AccountData") -> list[AuditAction]:
        actions: list[AuditAction] = []
        if previous.role_name != self.role_name:
            actions.append(AuditAction.ROLE_CHANGED)
        if previous.account_status != self.account_status:
            actions.append(AuditAction.STATUS_CHANGED)
        return actions

    def _save_account_update(
        self,
        user_id: int,
        session_token: str | None,
        address: str | None,
        zip_code: str | None,
    ) -> tuple[int, list[AuditAction]]:
        previous = AccountData.get_by_id(user_id)
        if previous is None:
            raise ValueError("Account does not exist")
        actions = self._changed_actions(previous)
        actor = AuditData.resolve_actor(session_token)
        require_account_change(previous, self, actor)
        self._update()
        if self.user_record is not None:
            self.user_record.update()
        if address is not None:
            _save_address(user_id, address, zip_code)
        if actions:
            SessionData(user_id=user_id).update()
        return actor, actions


def _require_user_id(user_id: int | None) -> int:
    if user_id is None or user_id <= 0:
        raise ValueError("An existing account is required")
    return user_id


def _save_address(user_id: int, address: str | None, zip_code: str | None) -> None:
    if address:
        DBService.execute(
            "INSERT INTO address (user_id, street, zip) VALUES (%s, %s, %s) "
            "ON DUPLICATE KEY UPDATE verified = IF(street <=> VALUES(street) AND zip <=> VALUES(zip), verified, FALSE), "
            "street = VALUES(street), zip = VALUES(zip)",
            (user_id, address, zip_code),
        )
    else:
        DBService.execute("DELETE FROM address WHERE user_id = %s", (user_id,))
