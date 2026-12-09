"""Validate and append UC01 precinct and UC05 vote-cast audit events.

Entries capture the actor, target entity, action, and timestamp (UC01-FR08).
Summaries hold identifiers and administrative values only; they never contain
vote selections (UC05-FR01, UC05-FR03).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlmodel import col, select

from models.auditing.audit_action import AuditAction
from models.dbservice import DBService

if TYPE_CHECKING:
    from models.auditing.audit import Audit

SYSTEM_ACTOR_ID = 0
SUMMARY_LIMIT = 1000

# Each action's target table and whether it names an affected account.
_TARGETS: dict[AuditAction, tuple[str, bool]] = {
    AuditAction.PRECINCT_PROFILE_SAVED: ("precinct", False),
    AuditAction.PRECINCT_COVERAGE_ADDED: ("precinct", False),
    AuditAction.PRECINCT_COVERAGE_REMOVED: ("precinct", False),
    AuditAction.PRECINCT_CONSTITUENCY_LINKED: ("precinct", False),
    AuditAction.PRECINCT_CONSTITUENCY_UNLINKED: ("precinct", False),
    AuditAction.PRECINCT_MANAGER_ASSIGNED: ("precinct", True),
    AuditAction.PRECINCT_MANAGER_UNASSIGNED: ("precinct", True),
    AuditAction.VOTER_PRECINCT_ASSIGNED: ("account", True),
    AuditAction.ELIGIBILITY_SNAPSHOT_TAKEN: ("election", False),
    # UC05-FR03: who voted in which election; never what they selected.
    AuditAction.VOTE_CAST: ("election", True),
    # UC12: the precinct ballot's activation window changed.
    AuditAction.BALLOT_ACTIVATED: ("ballot", False),
    AuditAction.BALLOT_DEACTIVATED: ("ballot", False),
    # UC14: a precinct declared; the election published once all declared.
    AuditAction.PRECINCT_RESULTS_DECLARED: ("precinct", False),
    AuditAction.ELECTION_RESULTS_DECLARED: ("election", False),
}
PRECINCT_AUDIT_ACTIONS = frozenset(_TARGETS)
# Automatic work triggered by the passage of time may use the system actor.
_SYSTEM_ACTIONS = frozenset(
    {AuditAction.ELIGIBILITY_SNAPSHOT_TAKEN, AuditAction.VOTER_PRECINCT_ASSIGNED}
)


def validate_precinct_event(
    *,
    actor_user_id: int | None,
    affected_user_id: int | None,
    action: AuditAction,
    table_name: str | None,
    row_id: int | None,
    summary: str,
) -> None:
    """Require the action's target table, identifiers, and existing accounts."""
    from models.users.account import Account

    expected_table, names_account = _TARGETS[action]
    if table_name != expected_table:
        raise ValueError("Invalid precinct audit table")
    if row_id is None or row_id <= 0:
        raise ValueError("Invalid precinct audit row identifier")
    if names_account != (affected_user_id is not None):
        raise ValueError("Invalid precinct audit affected account")
    if len(summary) > SUMMARY_LIMIT:
        raise ValueError("Precinct audit summary is too long")
    if actor_user_id is None or actor_user_id < 0:
        raise ValueError("Invalid audit account identifier")
    if actor_user_id == SYSTEM_ACTOR_ID and action not in _SYSTEM_ACTIONS:
        raise ValueError("A signed-in actor is required")
    wanted = {
        identifier
        for identifier in (actor_user_id, affected_user_id)
        if identifier is not None and identifier != SYSTEM_ACTOR_ID
    }
    found = set(
        DBService.execute(
            select(Account.user_id).where(col(Account.user_id).in_(wanted))
        ).all()
    )
    if found != wanted:
        raise ValueError("Audit account does not exist")


def record_precinct_event(
    action: AuditAction,
    *,
    actor_user_id: int,
    row_id: int,
    summary: str,
    affected_user_id: int | None = None,
    table_name: str | None = None,
    result_count: int | None = None,
) -> "Audit":
    """Append one event inside the caller's transaction when one is open."""
    from models.auditing.audit import Audit

    return Audit.create(
        actor_user_id=actor_user_id,
        affected_user_id=affected_user_id,
        action=action,
        table_name=table_name or _TARGETS[action][0],
        row_id=row_id,
        result_count=result_count,
        redacted_change_summary=summary[:SUMMARY_LIMIT],
    )
