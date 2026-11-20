"""Append-only account audit events persisted through DBService."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum

from models.dbservice import DBService, DictionaryCursor
from models.sessiondata import SessionData
from services.logger import get_logger
from services.security.hashing import hash_token

SYSTEM_ACTOR_ID = 0
logger = get_logger("services.account_audit")


class AuditAction(str, Enum):
    ACCOUNT_CREATED = "account_created"
    APPROVAL = "approval"
    DENIAL = "denial"
    ROLE_CHANGED = "role_changed"
    STATUS_CHANGED = "status_changed"
    CREDENTIAL_REISSUED = "credential_reissued"
    GEOGRAPHY_CREATED = "geography_created"
    GEOGRAPHY_UPDATED = "geography_updated"
    GEOGRAPHY_DELETED = "geography_deleted"
    VOTER_SEARCH = "voter_search"


@dataclass
class AuditData:
    """An audit event; both create and update append without changing history."""

    actor_user_id: int
    affected_user_id: int
    action: AuditAction
    request_id: int | None = None

    @staticmethod
    def create(
        actor_user_id: int,
        affected_user_id: int,
        action: AuditAction,
        *,
        request_id: int | None = None,
    ) -> AuditData:
        """Create and save an audit event."""
        event = AuditData(actor_user_id, affected_user_id, action, request_id)
        event.update()
        return event

    def update(self) -> None:
        """Append the current fields as a new event without changing history."""
        self.action = AuditAction(self.action)
        self._require_valid_event()
        affected_rows = DBService.execute(
            "INSERT INTO audit_event "
            "(actor_user_id, affected_user_id, action, occurred_at, request_id) "
            "VALUES (%s, %s, %s, UTC_TIMESTAMP(), %s)",
            (
                self.actor_user_id,
                self.affected_user_id,
                self.action.value,
                self.request_id,
            ),
        )
        if affected_rows != 1:
            raise RuntimeError("Audit event creation did not insert an event.")

    @staticmethod
    def resolve_actor(
        session_token: str | None = None,
        *,
        allowed_roles: tuple[str, ...] = ("Administrator",),
    ) -> int:
        """Resolve an authorized actor from a trusted cookie."""
        if session_token is None or not session_token.strip():
            raise PermissionError("An active authorized session is required")
        if not allowed_roles:
            raise ValueError("At least one authorized role is required")
        actor = SessionData.get_by_token_hash(hash_token(session_token.strip()))
        if (
            actor is None
            or actor["role_name"] not in allowed_roles
            or actor["user_id"] <= 0
        ):
            raise PermissionError("An active authorized session is required")
        return actor["user_id"]

    def _require_valid_event(self) -> None:
        _validate_event_accounts(self.actor_user_id, self.affected_user_id)
        if self.request_id is not None:
            query = (
                "SELECT request_id FROM profile_request "
                "WHERE request_id = %s AND applicant_user_id = %s"
            )
            params = (self.request_id, self.affected_user_id)
            request = DBService.get_row(query, params)
            if request is None:
                raise ValueError(
                    "Audit request does not belong to its affected account"
                )


def _validate_event_accounts(actor_user_id: int, affected_user_id: int) -> None:
    if actor_user_id < 0 or affected_user_id <= 0:
        raise ValueError("Invalid audit account identifier")
    query = "SELECT user_id FROM account WHERE user_id IN (%s, %s) ORDER BY user_id"
    params = (actor_user_id, affected_user_id)
    accounts = DBService.get_rows(query, params)
    existing_user_ids = {row["user_id"] for row in accounts}
    if affected_user_id not in existing_user_ids:
        raise ValueError("Audit target does not exist")
    if actor_user_id == SYSTEM_ACTOR_ID:
        if SYSTEM_ACTOR_ID in existing_user_ids:
            raise ValueError("System audit identity must not be a login account")
    elif actor_user_id not in existing_user_ids:
        raise ValueError("Audit actor does not exist")


# the tables a geography event can point at
GEOGRAPHY_AUDIT_TABLES = frozenset(
    {"state", "county", "city", "precinct", "electoral_constituency"}
)

# the actions that belong to geography events
GEOGRAPHY_AUDIT_ACTIONS = frozenset(
    {
        AuditAction.GEOGRAPHY_CREATED,
        AuditAction.GEOGRAPHY_UPDATED,
        AuditAction.GEOGRAPHY_DELETED,
    }
)

# the longest summary that gets saved
GEOGRAPHY_SUMMARY_LIMIT = 1000


# one audit event for a geographic unit
# actor_user_id = the account that did it
# action = what they did
# table_name, row_id = which unit it was done to
# summary = a short plain description of the change
# audit_id = the saved event's id, filled in after it's saved
@dataclass
class GeographyAuditData:
    actor_user_id: int
    action: AuditAction
    table_name: str
    row_id: int
    summary: str = ""
    audit_id: int | None = None

    # saves the event using the caller's cursor
    # so it commits or rolls back together with the change it describes
    # it never commits on its own
    @staticmethod
    def record(
        cursor: DictionaryCursor,
        *,
        actor_user_id: int,
        action: AuditAction,
        table_name: str,
        row_id: int,
        summary: str = "",
    ) -> GeographyAuditData:
        event = GeographyAuditData(
            actor_user_id, AuditAction(action), table_name, row_id, summary
        )
        event._require_valid_event(cursor)
        # affected_user_id stays empty, the unit is named by table_name and row_id
        cursor.execute(
            "INSERT INTO audit_event "
            "(actor_user_id, affected_user_id, action, occurred_at, table_name, "
            "row_id, redacted_change_summary) "
            "VALUES (%s, NULL, %s, UTC_TIMESTAMP(), %s, %s, %s)",
            (
                event.actor_user_id,
                event.action.value,
                event.table_name,
                event.row_id,
                event.summary,
            ),
        )
        audit_id = cursor.lastrowid
        if audit_id is None or audit_id <= 0:
            raise RuntimeError("Geography audit event creation returned no event ID.")
        event.audit_id = audit_id
        return event

    # refuses anything that isn't a real geography event
    # the actor has to be a real login account, never the System identity
    def _require_valid_event(self, cursor: DictionaryCursor) -> None:
        if self.action not in GEOGRAPHY_AUDIT_ACTIONS:
            raise ValueError("Not a geography audit action")
        if self.table_name not in GEOGRAPHY_AUDIT_TABLES:
            raise ValueError("Not a geography table")
        if self.row_id <= 0:
            raise ValueError("Invalid geography audit row identifier")
        if len(self.summary) > GEOGRAPHY_SUMMARY_LIMIT:
            raise ValueError("Geography audit summary is too long")
        if self.actor_user_id <= 0:
            raise ValueError("Invalid audit account identifier")
        cursor.execute(
            "SELECT user_id FROM account WHERE user_id = %s", (self.actor_user_id,)
        )
        if cursor.fetchone() is None:
            raise ValueError("Audit actor does not exist")


def notify_after_commit(
    notify: Callable[[], None] | None, affected_user_ids: Sequence[int]
) -> None:
    """Deliver once after commit; safe diagnostics cannot include message contents."""
    if notify is None:
        return
    try:
        notify()
    except Exception as error:
        logger.error(
            "Account notification failed actor_user_id=%s affected_user_ids=%s error_type=%s",
            SYSTEM_ACTOR_ID,
            list(affected_user_ids),
            type(error).__name__,
            private=True,
        )
