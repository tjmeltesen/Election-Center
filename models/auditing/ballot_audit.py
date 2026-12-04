"""Validate and append ballot changes through the shared audit model."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, NaiveDatetime, ValidationError
from sqlmodel import col, select

from models.auditing.audit_action import AuditAction
from models.dbservice import DBService
from models.users.account import Account

if TYPE_CHECKING:
    from models.auditing.audit import Audit

BALLOT_AUDIT_ACTIONS = frozenset(
    {
        AuditAction.BALLOT_GENERATED,
        AuditAction.BALLOT_REGENERATED,
        AuditAction.BALLOT_APPROVED,
    }
)
_BALLOT_TABLE_NAME = "ballot"


class BallotSummary(BaseModel):
    """Allow only ballot identifiers, a revision and UTC times."""

    model_config = {"extra": "forbid", "strict": True, "hide_input_in_errors": True}

    election_id: int = Field(gt=0)
    precinct_id: int = Field(gt=0)
    revision: int = Field(gt=0)
    activation_start: NaiveDatetime | None = None
    activation_end: NaiveDatetime | None = None


def validate_ballot_event(
    *,
    actor_user_id: int | None,
    action: AuditAction,
    table_name: str | None,
    row_id: int | None,
    summary: str,
) -> str:
    """Validate ballot metadata and return its canonical redacted summary."""
    if table_name != _BALLOT_TABLE_NAME or row_id is None or row_id <= 0:
        raise ValueError("Invalid ballot audit target")
    try:
        fields = BallotSummary.model_validate_json(summary)
    except ValidationError:
        raise ValueError("Invalid ballot audit summary") from None

    start, end = fields.activation_start, fields.activation_end
    if action == AuditAction.BALLOT_APPROVED:
        if start is None or end is None or start >= end:
            raise ValueError("Invalid ballot audit activation interval")
    elif start is not None or end is not None:
        raise ValueError("Unexpected ballot audit activation interval")

    if actor_user_id is None or actor_user_id <= 0:
        raise ValueError("Invalid audit account identifier")
    actor = DBService.execute(
        select(Account.user_id).where(col(Account.user_id) == actor_user_id)
    ).first()
    if actor is None:
        raise ValueError("Audit actor does not exist")
    return fields.model_dump_json(exclude_unset=True)


def record_ballot(
    *,
    actor_user_id: int,
    action: AuditAction,
    ballot_id: int,
    election_id: int,
    precinct_id: int,
    revision: int,
    activation_start: datetime | None = None,
    activation_end: datetime | None = None,
) -> Audit:
    """Append a ballot event in the caller's transaction using UTC times."""
    from models.auditing.audit import Audit

    if action not in BALLOT_AUDIT_ACTIONS:
        raise ValueError("Invalid ballot audit action")
    values: dict[str, object] = {
        "election_id": election_id,
        "precinct_id": precinct_id,
        "revision": revision,
    }
    if action != AuditAction.BALLOT_GENERATED or any(
        value is not None for value in (activation_start, activation_end)
    ):
        values.update(
            activation_start=_utc_naive(activation_start),
            activation_end=_utc_naive(activation_end),
        )
    try:
        summary = BallotSummary.model_validate(values)
    except ValidationError:
        raise ValueError("Invalid ballot audit summary") from None
    return Audit.create(
        actor_user_id=actor_user_id,
        action=action,
        table_name=_BALLOT_TABLE_NAME,
        row_id=ballot_id,
        redacted_change_summary=summary.model_dump_json(exclude_unset=True),
    )


def _utc_naive(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)
