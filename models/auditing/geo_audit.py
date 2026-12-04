"""Geography-specific checks and recording through the shared Audit model."""

from typing import TYPE_CHECKING

from sqlmodel import col, select

from models.auditing.audit_action import AuditAction
from models.dbservice import DBService

if TYPE_CHECKING:
    from models.auditing.audit import Audit

GEOGRAPHY_AUDIT_TABLES = frozenset(
    {"state", "county", "city", "precinct", "electoral_constituency"}
)
GEOGRAPHY_AUDIT_ACTIONS = frozenset(
    {
        AuditAction.GEOGRAPHY_CREATED,
        AuditAction.GEOGRAPHY_UPDATED,
        AuditAction.GEOGRAPHY_DELETED,
    }
)
GEOGRAPHY_SUMMARY_LIMIT = 1000


def validate_geography_event(
    *,
    actor_user_id: int | None,
    action: AuditAction,
    table_name: str | None,
    row_id: int | None,
    summary: str,
) -> None:
    """Require geography metadata and an existing signed-in actor.

    Raises ValueError for unsupported actions/tables, nonpositive IDs, summaries
    over 1000 characters, or an actor that no longer exists. System actor 0 cannot
    record geography events.
    """
    from models.users.account import Account

    if action not in GEOGRAPHY_AUDIT_ACTIONS:
        raise ValueError("Not a geography audit action")
    if table_name not in GEOGRAPHY_AUDIT_TABLES:
        raise ValueError("Not a geography table")
    if row_id is None or row_id <= 0:
        raise ValueError("Invalid geography audit row identifier")
    if len(summary) > GEOGRAPHY_SUMMARY_LIMIT:
        raise ValueError("Geography audit summary is too long")
    if actor_user_id is None or actor_user_id <= 0:
        raise ValueError("Invalid audit account identifier")
    actor = DBService.execute(
        select(Account.user_id).where(col(Account.user_id) == actor_user_id)
    ).first()
    if actor is None:
        raise ValueError("Audit actor does not exist")


def record_geography(
    *,
    actor_user_id: int,
    action: AuditAction,
    table_name: str,
    row_id: int,
    summary: str = "",
) -> "Audit":
    """Validate and append a geography event, returning the shared Audit record.

    Accepts an existing actor ID, geography action/table, affected row ID, and a
    sanitized summary. Audit.create performs field and geography validation in
    its transaction; existing outer transactions also include this audit write.
    """
    from models.auditing.audit import Audit

    return Audit.create(
        actor_user_id=actor_user_id,
        action=AuditAction(action),
        table_name=table_name,
        row_id=row_id,
        redacted_change_summary=summary,
    )


def record_model_geography(
    model: object, actor_user_id: int, action: str, row_id: int, summary: str
) -> "Audit":
    """Append a geography audit for a mapped table row."""
    return record_geography(
        actor_user_id=actor_user_id,
        action=AuditAction(action),
        table_name=str(getattr(model, "__tablename__")),
        row_id=row_id,
        summary=summary,
    )
