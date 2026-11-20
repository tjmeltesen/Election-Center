import json

from models.auditdata import AuditAction
from models.dbservice import DBService

SEARCH_REPEAT_WINDOW_MINUTES = 30


def criteria_summary(params: dict[str, str]) -> str:
    """Stable JSON for the applied criteria, so equal searches compare equal."""
    return json.dumps(params, sort_keys=True, separators=(",", ":"))


def last_search_summary(actor_user_id: int) -> str | None:
    """Criteria of this user's most recent search inside the repeat window."""
    row = DBService.get_row(
        "SELECT redacted_change_summary AS summary FROM audit_event "
        "WHERE actor_user_id = %s AND action = %s "
        "AND occurred_at >= UTC_TIMESTAMP() - INTERVAL %s MINUTE "
        "ORDER BY audit_id DESC LIMIT 1",
        (actor_user_id, AuditAction.VOTER_SEARCH.value, SEARCH_REPEAT_WINDOW_MINUTES),
    )
    return str(row["summary"]) if row is not None else None


def record_search(actor_user_id: int, summary: str, result_count: int) -> None:
    """Append one search record."""
    if actor_user_id <= 0:
        raise ValueError("A search must be recorded against a signed-in account")
    if result_count < 0:
        raise ValueError("Result count cannot be negative")
    inserted = DBService.execute(
        "INSERT INTO audit_event "
        "(actor_user_id, action, occurred_at, table_name, result_count, "
        "redacted_change_summary) "
        "VALUES (%s, %s, UTC_TIMESTAMP(), 'account', %s, %s)",
        (actor_user_id, AuditAction.VOTER_SEARCH.value, result_count, summary),
    )
    if inserted != 1:
        raise RuntimeError("Voter search audit record was not inserted")
