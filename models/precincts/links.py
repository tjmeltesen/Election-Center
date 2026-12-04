"""Constituency links and Poll Manager assignments for a precinct (steps 5-6)."""

from __future__ import annotations

from http import HTTPStatus
from typing import ClassVar, Self

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlmodel import (
    CheckConstraint,
    Field,
    ForeignKeyConstraint,
    Index,
    SQLModel,
    col,
    delete,
    select,
    update,
)

from models.auditing.audit_action import AuditAction
from models.dbservice import DBService
from models.geographic.constituency import Constituency
from models.precincts.errors import PrecinctError
from models.precincts.rules import (
    MAX_ID,
    lock_precinct,
    require_administrator,
    require_unfrozen,
)
from models.users.account import Account
from models.users.role import Role
from services.security.submissionValidation import GeographyName, field_errors

ELECTED_BODY_SUGGESTIONS = (
    "U.S. House of Representatives",
    "State Senate",
    "State House",
    "County Board of Supervisors",
    "City Council",
    "School Board",
)


class PrecinctConstituencyBase(SQLModel):
    model_config = {"extra": "forbid", "hide_input_in_errors": True}

    elected_body: GeographyName = Field(min_length=1, max_length=100)
    constituency_id: int = Field(gt=0, le=MAX_ID)


class PrecinctConstituency(SQLModel, table=True):
    """A precinct's constituency for one elected body (UC01-FR04)."""

    __tablename__: ClassVar[str] = "precinct_constituency"
    __table_args__ = (
        Index("constituency_id", "constituency_id"),
        CheckConstraint("CHAR_LENGTH(TRIM(elected_body)) > 0"),
        ForeignKeyConstraint(
            ["precinct_id"],
            ["precinct.precinct_id"],
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        ForeignKeyConstraint(
            ["constituency_id"],
            ["electoral_constituency.constituency_id"],
            ondelete="RESTRICT",
            onupdate="CASCADE",
        ),
    )

    precinct_id: int = Field(primary_key=True)
    elected_body: str = Field(primary_key=True, max_length=100)
    constituency_id: int = Field(nullable=False)

    @classmethod
    def for_precinct(cls, precinct_id: int) -> list[Self]:
        return list(
            DBService.execute(
                select(cls)
                .where(col(cls.precinct_id) == precinct_id)
                .order_by(col(cls.elected_body))
            ).all()
        )

    @classmethod
    def link(cls, precinct_id: int, *, actor_user_id: int, **values: object) -> bool:
        """Link or replace the precinct's constituency for an elected body.

        A constituency always represents the same elected body wherever it is
        linked. Returns True when the stored link changed.
        """
        from models.auditing.precinct_audit import record_precinct_event

        try:
            data = PrecinctConstituencyBase.model_validate(values)
        except ValidationError as error:
            raise PrecinctError(field_errors(error)) from None
        try:
            with DBService.transaction():
                require_administrator(actor_user_id)
                lock_precinct(precinct_id)
                require_unfrozen(precinct_id)
                constituency = DBService.execute(
                    select(Constituency)
                    .where(col(Constituency.constituency_id) == data.constituency_id)
                    .with_for_update()
                ).first()
                if constituency is None:
                    raise PrecinctError(
                        {"constituency_id": "Select an existing constituency"}
                    )
                other_body = DBService.execute(
                    select(cls.elected_body).where(
                        col(cls.constituency_id) == data.constituency_id,
                        col(cls.elected_body) != data.elected_body,
                    )
                ).first()
                if other_body is not None:
                    raise PrecinctError(
                        {
                            "elected_body": (
                                f"{constituency.constituency_name} is already "
                                f"linked as a {other_body} constituency"
                            )
                        },
                        HTTPStatus.CONFLICT,
                    )
                previous = DBService.execute(
                    select(cls)
                    .where(
                        col(cls.precinct_id) == precinct_id,
                        col(cls.elected_body) == data.elected_body,
                    )
                    .with_for_update()
                ).first()
                if previous is not None:
                    if previous.constituency_id == data.constituency_id:
                        return False
                    DBService.execute(
                        update(cls)
                        .where(
                            col(cls.precinct_id) == precinct_id,
                            col(cls.elected_body) == data.elected_body,
                        )
                        .values(constituency_id=data.constituency_id)
                        .execution_options(synchronize_session=False)
                    )
                else:
                    DBService.execute(cls(precinct_id=precinct_id, **data.model_dump()))
                record_precinct_event(
                    AuditAction.PRECINCT_CONSTITUENCY_LINKED,
                    actor_user_id=actor_user_id,
                    row_id=precinct_id,
                    summary=(
                        f"{data.elected_body}: "
                        f"{previous.constituency_id if previous else 'none'} -> "
                        f"{data.constituency_id}"
                    ),
                )
        except IntegrityError as error:
            if getattr(error.orig, "args", (None,))[0] == 1062:
                raise PrecinctError(
                    {
                        "elected_body": "This elected body was just linked. Reload and try again."
                    },
                    HTTPStatus.CONFLICT,
                ) from None
            raise
        return True

    @classmethod
    def unlink(cls, precinct_id: int, elected_body: str, *, actor_user_id: int) -> None:
        from models.auditing.precinct_audit import record_precinct_event

        with DBService.transaction():
            require_administrator(actor_user_id)
            lock_precinct(precinct_id)
            require_unfrozen(precinct_id)
            removed = DBService.execute(
                delete(cls).where(
                    col(cls.precinct_id) == precinct_id,
                    col(cls.elected_body) == elected_body,
                )
            ).rowcount
            if not removed:
                raise PrecinctError(
                    {"elected_body": "This precinct has no link for that body"},
                    HTTPStatus.NOT_FOUND,
                )
            record_precinct_event(
                AuditAction.PRECINCT_CONSTITUENCY_UNLINKED,
                actor_user_id=actor_user_id,
                row_id=precinct_id,
                summary=elected_body,
            )


def poll_manager_role_id() -> int:
    role = DBService.execute(
        select(Role.role_id).where(col(Role.role_name) == "Poll Manager")
    ).first()
    if role is None:
        raise RuntimeError("Poll Manager role is not configured")
    return int(role)


def precinct_managers(precinct_id: int) -> list[tuple[int, str]]:
    """Poll Managers linked to a precinct as (account ID, display name)."""
    from models.users.user import User

    return [
        (row[0], row[1])
        for row in DBService.execute(
            select(Account.user_id, User.name)
            .join(User, col(User.user_id) == col(Account.user_id))
            .where(
                col(Account.precinct_id) == precinct_id,
                col(Account.role_id) == poll_manager_role_id(),
            )
            .order_by(col(User.name), col(Account.user_id))
        ).all()
    ]


def assign_manager(precinct_id: int, manager_id: int, *, actor_user_id: int) -> bool:
    """Link a Poll Manager to this precinct, moving them if needed (UC01-FR05).

    A Poll Manager manages one precinct; ``account.precinct_id`` stores it.
    Returns False when the manager was already assigned here.
    """
    from models.auditing.precinct_audit import record_precinct_event

    with DBService.transaction():
        require_administrator(actor_user_id)
        lock_precinct(precinct_id)
        account = _lock_manager(manager_id)
        if account.precinct_id == precinct_id:
            return False
        DBService.execute(
            update(Account)
            .where(col(Account.user_id) == manager_id)
            .values(precinct_id=precinct_id)
            .execution_options(synchronize_session=False)
        )
        record_precinct_event(
            AuditAction.PRECINCT_MANAGER_ASSIGNED,
            actor_user_id=actor_user_id,
            affected_user_id=manager_id,
            row_id=precinct_id,
            summary=f"previous precinct_id: {account.precinct_id or 'none'}",
        )
    return True


def unassign_manager(precinct_id: int, manager_id: int, *, actor_user_id: int) -> None:
    from models.auditing.precinct_audit import record_precinct_event

    with DBService.transaction():
        require_administrator(actor_user_id)
        lock_precinct(precinct_id)
        account = _lock_manager(manager_id)
        if account.precinct_id != precinct_id:
            raise PrecinctError(
                {"manager_id": "That Poll Manager is not assigned to this precinct"},
                HTTPStatus.NOT_FOUND,
            )
        DBService.execute(
            update(Account)
            .where(col(Account.user_id) == manager_id)
            .values(precinct_id=None)
            .execution_options(synchronize_session=False)
        )
        record_precinct_event(
            AuditAction.PRECINCT_MANAGER_UNASSIGNED,
            actor_user_id=actor_user_id,
            affected_user_id=manager_id,
            row_id=precinct_id,
            summary="unassigned",
        )


def _lock_manager(manager_id: int) -> Account:
    """Lock an account and require the Poll Manager role (UC01-A6)."""
    if type(manager_id) is not int or not 0 < manager_id <= MAX_ID:
        raise PrecinctError({"manager_id": "Select a Poll Manager"})
    account = DBService.execute(
        select(Account).where(col(Account.user_id) == manager_id).with_for_update()
    ).first()
    if account is None or account.role_id != poll_manager_role_id():
        raise PrecinctError(
            {"manager_id": "Only accounts with the Poll Manager role can be assigned"}
        )
    return account
