"""Audit checks and recording for election setup."""

from typing import TYPE_CHECKING

from sqlmodel import col, select

from models.auditing.audit_action import AuditAction
from models.dbservice import DBService

if TYPE_CHECKING:
    from models.auditing.audit import Audit

ELECTION_AUDIT_TABLES = frozenset({"election", "race", "candidate"})
ELECTION_AUDIT_ACTIONS = frozenset(
    {
        AuditAction.ELECTION_CREATED,
        AuditAction.ELECTION_UPDATED,
        AuditAction.ELECTION_DELETED,
        AuditAction.RACE_CREATED,
        AuditAction.RACE_UPDATED,
        AuditAction.RACE_DELETED,
        AuditAction.CANDIDATE_CREATED,
        AuditAction.CANDIDATE_UPDATED,
        AuditAction.CANDIDATE_DELETED,
        AuditAction.RACE_RESULTS_RELEASED,
    }
)
ELECTION_SUMMARY_LIMIT = 1000


def validate_election_event(
    *,
    actor_user_id: int | None,
    action: AuditAction,
    table_name: str | None,
    row_id: int | None,
    summary: str,
) -> None:
    """Make sure it's a real election event by a real, signed-in actor (system actor 0 can't)."""
    from models.users.account import Account

    if action not in ELECTION_AUDIT_ACTIONS:
        raise ValueError("Not an election audit action")
    if table_name not in ELECTION_AUDIT_TABLES:
        raise ValueError("Not an election table")
    if row_id is None or row_id <= 0:
        raise ValueError("Invalid election audit row identifier")
    if len(summary) > ELECTION_SUMMARY_LIMIT:
        raise ValueError("Election audit summary is too long")
    if actor_user_id is None or actor_user_id <= 0:
        raise ValueError("Invalid audit account identifier")
    actor = DBService.execute(
        select(Account.user_id).where(col(Account.user_id) == actor_user_id)
    ).first()
    if actor is None:
        raise ValueError("Audit actor does not exist")


def record_election(
    *,
    actor_user_id: int,
    action: AuditAction,
    table_name: str,
    row_id: int,
    summary: str = "",
) -> "Audit":
    """Save an election audit event; inside an outer transaction it commits or rolls back with the change."""
    from models.auditing.audit import Audit

    return Audit.create(
        actor_user_id=actor_user_id,
        action=AuditAction(action),
        table_name=table_name,
        row_id=row_id,
        redacted_change_summary=summary,
    )
