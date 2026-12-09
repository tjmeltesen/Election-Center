"""Account records and atomic writes across their related tables."""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any, ClassVar, Self, TYPE_CHECKING

from pydantic import ValidationError, NaiveDatetime, StrictBool, field_validator
from sqlalchemy.orm import contains_eager, relationship
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import (
    Field,
    ForeignKeyConstraint,
    Index,
    Relationship,
    SQLModel,
    col,
    delete,
    func,
    or_,
    select,
    update,
)
from sqlmodel.sql.expression import SelectOfScalar

from models.auditing.audit_action import AuditAction
from models.dbservice import DBService
from models.users.address import Address
from models.users.role import Role
from services.security.submissionValidation import field_errors
from services.security import submissionValidation as validation
from models.users.user import User
from models.geographic.precinct import Precinct
from services.security.submissionValidation import ALLOWED_ROLES, ALLOWED_STATUSES

if TYPE_CHECKING:
    from services.internal.documentStorage import StoredDocument

ACCOUNT_PAGE_SIZE = 25
ACCOUNT_MANAGER_ROLES = ("Administrator", "Poll Manager")
# Poll Managers manage Voter accounts only; Admin and Manager IDs are Admin-only.
POLL_MANAGER_MANAGED_ROLES = frozenset({"Voter"})
PRIVILEGED_ACCOUNT_DENIED = "Only an Administrator can create or manage Administrator and Poll Manager accounts."


def require_account_authority(actor_user_id: int, *target_roles: str) -> None:
    """Allow Administrators any role; limit Poll Managers to Voter accounts.

    Raises PermissionError when the actor is not an Administrator and any
    target role (the account's current or requested role) is privileged.
    """
    actor_role = DBService.execute(
        select(col(Role.role_name))
        .select_from(Account)
        .join(Role, col(Role.role_id) == col(Account.role_id))
        .where(col(Account.user_id) == actor_user_id)
    ).first()
    if actor_role == "Administrator":
        return
    if actor_role == "Poll Manager" and set(target_roles) <= POLL_MANAGER_MANAGED_ROLES:
        return
    raise PermissionError(PRIVILEGED_ACCOUNT_DENIED)


_LOCKOUT_MINUTES = int(os.getenv("LOCKOUT_MINUTES", "15"))
_MAX_FAILED_ATTEMPTS = int(os.getenv("MAX_FAILED_ATTEMPTS", "3"))


class AccountBase(SQLModel):
    """Validate supplied role, precinct, and account status fields."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
    }

    role_id: int = Field(default=None, gt=0)
    precinct_id: int | None = Field(default=None, gt=0)
    account_status: str = Field(default="Pending", min_length=1, max_length=50)
    must_change_password: StrictBool = False

    @field_validator("account_status")
    @classmethod
    def check_account_status(cls, value: str) -> str:
        status = validation.normalize_account_status(value)
        if status is None:
            raise ValueError("Select a supported account status")
        return status


class Account(SQLModel, table=True):
    """Account fields and workflows for authorization, audit, and login state."""

    __tablename__: ClassVar[str] = "account"
    __table_args__ = (
        Index("role_id", "role_id"),
        Index("precinct_id", "precinct_id"),
        ForeignKeyConstraint(
            ["role_id"], ["role.role_id"], ondelete="RESTRICT", onupdate="CASCADE"
        ),
        ForeignKeyConstraint(
            ["precinct_id"],
            ["precinct.precinct_id"],
            ondelete="RESTRICT",
            onupdate="CASCADE",
        ),
        Index("ix_account_role_status", "role_id", "account_status"),
    )

    user_id: int | None = Field(default=None, primary_key=True)
    role_id: int = Field(nullable=False)
    precinct_id: int | None = Field(default=None)
    account_status: str = Field(default="Approved", max_length=50, nullable=False)
    must_change_password: bool = Field(
        default=False, nullable=False, sa_column_kwargs={"server_default": "0"}
    )
    failed_attempts: int = Field(
        default=0, nullable=False, sa_column_kwargs={"server_default": "0"}
    )
    locked_until: NaiveDatetime | None = Field(default=None)

    role: Role = Relationship()
    user: User = Relationship(back_populates="accounts")
    # sa_relationship escape hatch: future annotations make Address | None unresolvable
    address: Address | None = Relationship(
        sa_relationship=relationship(Address, uselist=False, passive_deletes="all")
    )
    precinct: Precinct | None = Relationship(sa_relationship=relationship(Precinct))

    def __getattr__(self, name: str) -> Any:
        """Resolve public attributes through user, role, or precinct relationships.

        Raises AttributeError if the attribute is private or no relation owns it.
        """
        if name.startswith("_") or name in {"user", "role", "precinct"}:
            raise AttributeError(f"'Account' object has no attribute '{name}'")
        for target in ("user", "role", "precinct"):
            target_obj = self.__dict__.get(target)
            if target_obj is None:
                try:
                    target_obj = object.__getattribute__(self, target)
                except AttributeError:
                    target_obj = None
            if target_obj and hasattr(target_obj, name):
                return getattr(target_obj, name)
        raise AttributeError(f"'Account' object has no attribute '{name}'")

    @classmethod
    def get_by_id(
        cls, user_id: int, *, include_address: bool = False
    ) -> Account | None:
        """Load the account and its relationships, including address when requested."""
        query = (
            select(cls)
            .outerjoin(cls.user)  # type: ignore[arg-type]
            .outerjoin(cls.role)  # type: ignore[arg-type]
            .outerjoin(cls.precinct)  # type: ignore[arg-type]
            .options(
                contains_eager(cls.user),  # type: ignore[arg-type]
                contains_eager(cls.role),  # type: ignore[arg-type]
                contains_eager(cls.precinct),  # type: ignore[arg-type]
            )
            .where(col(cls.user_id) == user_id)
        )
        if include_address:
            address = cls.address
            query = query.outerjoin(address).options(contains_eager(address))  # type: ignore[arg-type]
        return DBService.execute(query).first()

    @classmethod
    def create(
        cls,
        *,
        session_token: str | None = None,
        notify: Callable[[], None] | None = None,
        documents: list[StoredDocument] | None = None,
        **values: object,
    ) -> Self:
        """Validate account fields and create the account with its audit event.

        Args:
            session_token: Administrator session for privileged creation. Without
                one, only a Voter without a forced password change can be created.
            notify: Optional callback dispatched after the transaction commits.
            documents: Optional pair of stored documents for a Pending Voter.
            **values: AccountBase fields: role_id, precinct_id, account_status,
                and must_change_password. Personal and address records are created
                separately through User.create and Address.create.

        Returns:
            The persisted account with its role attached. Pending accounts also
            receive a profile review request within the same transaction.

        Raises:
            ValueError: Submitted fields, role, or document combination is invalid.
            PermissionError: Privileged creation lacks an authorized session.

        Callers creating related personal/address records must wrap the complete
        workflow in DBService.transaction() to commit or roll back together.
        """
        from models.auditing.audit import Audit, notify_after_commit
        from models.reviews.profile_request import ProfileRequest
        from models.reviews.identification_evidence import IdentificationEvidence

        if "role_id" not in values:
            raise ValueError({"role_id": "Field required"})
        try:
            submitted = AccountBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        with DBService.transaction():
            actor = (
                Audit.resolve_actor(session_token, allowed_roles=ACCOUNT_MANAGER_ROLES)
                if session_token is not None
                else None
            )
            role = Role.get_by_id(submitted.role_id)
            if role is None:
                raise ValueError("Account role does not exist")
            if session_token is None and (
                role.role_name != "Voter" or submitted.must_change_password
            ):
                raise PermissionError(
                    "An administrator session is required to create privileged accounts"
                )
            if actor is not None:
                require_account_authority(actor, role.role_name)
            if documents is not None and (
                len(documents) != 2
                or role.role_name != "Voter"
                or submitted.account_status != "Pending"
            ):
                raise ValueError("Pending Voter requires exactly two documents")
            # Never reuse account identities retained by audit history.
            maxima = [
                select(func.coalesce(func.max(column), 0)).scalar_subquery()
                for column in (
                    cls.user_id,
                    Audit.actor_user_id,
                    Audit.affected_user_id,
                )
            ]
            user_id = DBService.execute(select(func.greatest(*maxima) + 1)).one()
            account = cls(
                user_id=user_id,
                role=role,
                **submitted.model_dump(),
            )
            DBService.execute(account)
            if submitted.account_status == "Pending":
                request = ProfileRequest.create(applicant_user_id=user_id)
                for document in documents or []:
                    IdentificationEvidence.create(
                        request_id=request.request_id,
                        document_type=document.document_type,
                        document_reference=document.document_reference,
                    )
            Audit.create(
                actor_user_id=user_id if actor is None else actor,
                affected_user_id=user_id,
                action=AuditAction.ACCOUNT_CREATED,
            )
        notify_after_commit(notify, [user_id])
        return account

    @classmethod
    def bootstrap(cls, email: str, password_hash: str, name: str) -> None:
        """Initialize the configured administrator; called only by database setup."""
        from models.auditing.audit import Audit

        with DBService.transaction():
            existing = User.get_by_email(email)
            if existing is not None:
                account = cls.get_by_id(existing.user_id)
                if (
                    account is None
                    or account.role.role_name != "Administrator"
                    or account.account_status != "Approved"
                ):
                    raise ValueError(
                        "Bootstrap email must belong to an Approved Administrator"
                    )
                return
            role = Role.get_by_name("Administrator")
            if role is None:
                raise ValueError("Administrator role does not exist")
            maxima = [
                select(func.coalesce(func.max(column), 0)).scalar_subquery()
                for column in (cls.user_id, Audit.actor_user_id, Audit.affected_user_id)
            ]
            user_id = DBService.execute(select(func.greatest(*maxima) + 1)).one()
            DBService.execute(
                cls(user_id=user_id, role_id=role.role_id, account_status="Approved")
            )
            User.create(
                user_id=user_id, email=email, password_hash=password_hash, name=name
            )

    def update(
        self,
        *,
        session_token: str | None = None,
        notify: Callable[[], None] | None = None,
        **values: object,
    ) -> bool:
        """Validate and save supplied account fields with administrator authority.

        Args:
            session_token: Administrator or Poll Manager session authorizing the
                update; only an Administrator session may change precinct_id.
            notify: Optional callback dispatched after a changed account commits.
            **values: AccountBase fields: role_id, precinct_id, account_status,
                and must_change_password. Omitted fields remain unchanged.

        Returns:
            True if any stored account field changed, otherwise False.

        Raises:
            ValueError: The account, submitted fields, role, or precinct is invalid.
            PermissionError: Authorization fails, status management is disallowed,
                or a change would disable the caller or last usable Administrator.

        Audits changes and revokes sessions in the same transaction. Personal and
        address updates belong to their own models.
        """
        from models.auditing.audit import Audit, notify_after_commit
        from models.users.session import Session

        if not self.user_id or self.user_id <= 0:
            raise ValueError("An existing account is required")
        try:
            submitted = AccountBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        supplied = submitted.model_dump(exclude_unset=True)
        if not supplied:
            return False
        with DBService.transaction():
            previous = type(self).get_by_id(self.user_id)
            if previous is None:
                raise ValueError("Account does not exist")
            actor = Audit.resolve_actor(
                session_token, allowed_roles=ACCOUNT_MANAGER_ROLES
            )
            if "precinct_id" in supplied:
                Audit.resolve_actor(session_token)
            role = previous.role
            if "role_id" in supplied:
                candidate_role = Role.get_by_id(submitted.role_id)
                if candidate_role is None:
                    raise ValueError("Account role does not exist")
                role = candidate_role
            if role.role_name not in ALLOWED_ROLES:
                raise ValueError("Select exactly one supported role.")
            require_account_authority(actor, previous.role.role_name, role.role_name)
            status = supplied.get("account_status", previous.account_status)
            require_setup = supplied.get(
                "must_change_password", previous.must_change_password
            )
            if previous.account_status not in {"Approved", "Suspended"}:
                raise PermissionError(
                    "Only Approved or Suspended accounts can be managed."
                )
            if status not in {"Approved", "Suspended"}:
                raise ValueError("Select Approved or Suspended.")
            if (
                actor == self.user_id
                and previous.role.role_name != "Administrator"
                and (
                    role.role_name != previous.role.role_name
                    or (previous.account_status == "Approved" and status == "Suspended")
                )
            ):
                raise PermissionError(
                    "You cannot change the role or suspend your own account."
                )
            disables_admin = (
                role.role_name != "Administrator"
                or (previous.account_status == "Approved" and status == "Suspended")
                or (not previous.must_change_password and require_setup)
            )
            if previous.role.role_name == "Administrator" and disables_admin:
                if actor == self.user_id:
                    raise PermissionError(
                        "You cannot demote, suspend, or force password setup on your own account."
                    )
                administrator = DBService.execute(
                    select(Account.user_id)
                    .join(Account.role)  # type: ignore[arg-type]
                    .where(
                        col(Account.user_id) != self.user_id,
                        col(Role.role_name) == "Administrator",
                        col(Account.account_status) == "Approved",
                        col(Account.must_change_password) == False,
                    )
                    .limit(1)
                ).first()
                if administrator is None:
                    raise PermissionError(
                        "Another Approved Administrator with completed password setup is required."
                    )
            precinct = previous.precinct
            if "precinct_id" in supplied:
                precinct = None
                if submitted.precinct_id is not None:
                    precinct = DBService.execute(
                        select(Precinct).where(
                            col(Precinct.precinct_id) == submitted.precinct_id
                        )
                    ).first()
                    if precinct is None:
                        raise ValueError("Account precinct does not exist")
            changes = {
                field: value
                for field, value in supplied.items()
                if value != getattr(previous, field)
            }
            actions: list[AuditAction] = []
            if "role_id" in changes:
                actions.append(AuditAction.ROLE_CHANGED)
            if "account_status" in changes:
                actions.append(AuditAction.STATUS_CHANGED)
            if changes.keys() - {"role_id", "account_status"}:
                actions.append(AuditAction.ACCOUNT_UPDATED)
            if changes:
                DBService.execute(
                    update(type(self))
                    .where(col(type(self).user_id) == self.user_id)
                    .values(**changes)
                    .execution_options(synchronize_session=False)
                )
                Session.revoke(user_id=self.user_id)
            for action in actions:
                Audit.create(
                    actor_user_id=actor, affected_user_id=self.user_id, action=action
                )
        self.sqlmodel_update(changes)
        if "role_id" in changes:
            self.role = role
        if "precinct_id" in changes:
            self.precinct = precinct
        if changes:
            notify_after_commit(notify, [self.user_id])
        return bool(changes)

    def remove(self) -> None:
        """Delete this account; database foreign-key actions handle dependents.

        Raises ValueError if this instance has no positive user_id.
        """
        if not self.user_id or self.user_id <= 0:
            raise ValueError("An existing account is required")
        DBService.execute(delete(Account).where(col(Account.user_id) == self.user_id))

    def record_failed_login(
        self,
        max_attempts: int = _MAX_FAILED_ATTEMPTS,
        lockout_minutes: int = _LOCKOUT_MINUTES,
    ) -> datetime | None:
        """Increment failed attempts under a row lock and set lockout if needed.

        Args:
            max_attempts: Failure count at which lockout begins.
            lockout_minutes: Duration of the lockout from the current UTC time.

        Returns:
            The account's naive UTC lockout deadline, or None if not locked.
        """
        with DBService.transaction():
            record = DBService.execute(
                select(Account)
                .where(col(Account.user_id) == self.user_id)
                .with_for_update()
            ).first()
            if record is not None:
                record.failed_attempts += 1
                if record.failed_attempts >= max_attempts:
                    record.locked_until = datetime.now(timezone.utc).replace(
                        tzinfo=None
                    ) + timedelta(minutes=lockout_minutes)
                DBService.execute(record)
                self.failed_attempts, self.locked_until = (
                    record.failed_attempts,
                    record.locked_until,
                )
        return self.locked_until

    def clear_failed_logins(self) -> None:
        """Clear stored and in-memory failed-attempt count and lockout deadline."""
        DBService.execute(
            update(Account)
            .where(col(Account.user_id) == self.user_id)
            .values(failed_attempts=0, locked_until=None)
        )
        self.failed_attempts, self.locked_until = 0, None

    @classmethod
    def replace_credentials(
        cls, user_id: int, password_hash: str, *, require_setup: bool = False
    ) -> None:
        """Replace credentials and invalidate existing access atomically.

        Args:
            user_id: Positive account identifier.
            password_hash: Already-generated password-storage hash.
            require_setup: Whether the next login must complete password setup.

        Revokes sessions, consumes recovery tokens, and clears login lockout.
        Authorization and password policy belong to the calling workflow.
        """
        from models.users.recovery import Recovery
        from models.users.session import Session

        with DBService.credential_lock(user_id), DBService.transaction():
            User.save_password_hash(user_id, password_hash)
            Session.revoke(user_id=user_id)
            Recovery.consume_for_user(user_id)
            DBService.execute(
                update(cls)
                .where(col(cls.user_id) == user_id)
                .values(
                    failed_attempts=0,
                    locked_until=None,
                    must_change_password=require_setup,
                )
            )

    @classmethod
    def list_for_management(
        cls,
        *,
        q: str = "",
        role: str = "",
        status: str = "",
        page: int = 1,
        conditions: list[ColumnElement[bool]] | None = None,
    ) -> list[Account]:
        """Return an ID-ordered page with user/role data loaded before detaching.

        q searches name/email or exact ID; role/status and trusted predicates filter.
        Raises ValueError for invalid filters/page. Caller must authorize access.
        """
        if page < 1:
            raise ValueError("Page must be a positive integer")
        statement = cls._management_statement(
            q=q, role=role, status=status, conditions=conditions
        )
        return list(
            DBService.execute(
                statement.options(
                    contains_eager(cls.user),  # type: ignore[arg-type]
                    contains_eager(cls.role),  # type: ignore[arg-type]
                )
                .order_by(col(cls.user_id))
                .offset((page - 1) * ACCOUNT_PAGE_SIZE)
                .limit(ACCOUNT_PAGE_SIZE)
            ).all()
        )

    @classmethod
    def count_for_management(
        cls,
        *,
        q: str = "",
        role: str = "",
        status: str = "",
        conditions: list[ColumnElement[bool]] | None = None,
    ) -> int:
        """Count accounts using the same validated filters as the row query."""
        statement = cls._management_statement(
            q=q, role=role, status=status, conditions=conditions
        )
        return DBService.execute(
            select(func.count()).select_from(statement.subquery())
        ).one()

    @classmethod
    def _management_statement(
        cls,
        *,
        q: str,
        role: str,
        status: str,
        conditions: list[ColumnElement[bool]] | None,
    ) -> SelectOfScalar[Account]:
        """Build validated row/count filters without mutating caller predicates.

        Name/email searches are literal substrings. Positive numeric queries also
        match an exact account ID. Additional predicates come from trusted code.
        """
        q, role, status = q.strip(), role.strip(), status.strip()
        if len(q) > 255:
            raise ValueError("Search must be at most 255 characters")
        if role and role not in ALLOWED_ROLES:
            raise ValueError("Select a supported role")
        if status and status not in ALLOWED_STATUSES:
            raise ValueError("Select a supported account status")
        filters = list(conditions or [])
        if q:
            matches = [
                func.locate(func.lower(q), func.lower(col(User.name))) > 0,
                func.locate(func.lower(q), func.lower(col(User.email))) > 0,
            ]
            if q.isascii() and q.isdecimal() and len(q) <= 10:
                identifier = int(q)
                if 0 < identifier <= 2_147_483_647:
                    matches.append(col(cls.user_id) == identifier)
            filters.append(or_(*matches))
        if role:
            filters.append(col(Role.role_name) == role)
        if status:
            filters.append(col(cls.account_status) == status)
        return (
            select(cls)
            .outerjoin(cls.user)  # type: ignore[arg-type]
            .outerjoin(cls.role)  # type: ignore[arg-type]
            .where(*filters)
        )
