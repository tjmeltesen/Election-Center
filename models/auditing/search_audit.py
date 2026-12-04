"""Voter-search audit checks, criteria summaries, and repeat detection."""

import json
from datetime import datetime, timedelta, timezone
from models.auditing.audit import Audit
from models.auditing.audit_action import AuditAction
from models.dbservice import DBService
from sqlmodel import col, select

SEARCH_REPEAT_WINDOW_MINUTES = 30


def criteria_summary(params: dict[str, str]) -> str:
    """Stable JSON for the applied criteria, so equal searches compare equal."""
    return json.dumps(params, sort_keys=True, separators=(",", ":"))


def last_search_summary(actor_user_id: int) -> str | None:
    """Criteria of this user's most recent search inside the repeat window."""
    boundary = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
        minutes=SEARCH_REPEAT_WINDOW_MINUTES
    )
    with DBService.transaction():
        row = DBService.execute(
            select(Audit.redacted_change_summary)
            .where(
                col(Audit.actor_user_id) == actor_user_id,
                col(Audit.action) == AuditAction.VOTER_SEARCH.value,
                col(Audit.occurred_at) >= boundary,
            )
            .order_by(col(Audit.audit_id).desc())
            .limit(1)
        ).first()
        return str(row) if row is not None else None


def record_search(actor_user_id: int, summary: str, result_count: int) -> None:
    """Append one search record."""
    Audit.create(
        actor_user_id=actor_user_id,
        action=AuditAction.VOTER_SEARCH,
        table_name="account",
        result_count=result_count,
        redacted_change_summary=summary,
    )


def validate_search_event(actor_user_id: int | None, result_count: int | None) -> None:
    """Require an existing signed-in actor and a nonnegative search result count.

    Raises ValueError if either field is invalid or the actor no longer exists.
    Called by Audit.create within its transaction.
    """
    from models.users.account import Account

    if actor_user_id is None or actor_user_id <= 0:
        raise ValueError("A search must be recorded against a signed-in account")
    if result_count is None or result_count < 0:
        raise ValueError("A nonnegative search result count is required")
    actor = DBService.execute(
        select(Account.user_id).where(col(Account.user_id) == actor_user_id)
    ).first()
    if actor is None:
        raise ValueError("Audit actor does not exist")
