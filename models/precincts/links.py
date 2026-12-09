"""Poll Manager assignments for precincts."""

from __future__ import annotations

from http import HTTPStatus

from sqlmodel import col, select, update

from models.auditing.audit_action import AuditAction
from models.dbservice import DBService
from models.precincts.errors import PrecinctError
from models.precincts.rules import MAX_ID, lock_precinct, require_administrator
from models.users.account import Account
from models.users.role import Role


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
