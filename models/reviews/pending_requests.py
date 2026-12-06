"""Validated filters and display details for pending profile-request accounts."""

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from models.users.account import Account
from models.users.address import Address
from models.dbservice import DBService
from models.reviews.profile_request import ProfileRequest
from services.logger import get_logger
from services.security.submissionValidation import valid_role, valid_zip
from sqlmodel import and_, col, select
from typing import Any

logger = get_logger(__name__)


@dataclass
class PendingFilters:
    q: str = ""
    start_date: str = ""
    end_date: str = ""
    zip_code: str = ""
    role: str = ""

    def __post_init__(self) -> None:
        self.q = self.q.strip()
        self.start_date = self.start_date.strip()
        self.end_date = self.end_date.strip()
        self.zip_code = self.zip_code.strip()
        self.role = self.role.strip()


def _parse_date(value: str) -> date:
    """Require a full calendar date rather than Python's other ISO forms."""
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None:
        raise ValueError("Use YYYY-MM-DD.")
    return date.fromisoformat(value)


def _utc_boundary(value: str, *, next_day: bool = False) -> datetime:
    day = _parse_date(value)
    if next_day:
        day += timedelta(days=1)
    return datetime.combine(day, time.min)


def validate_filters(filters: PendingFilters) -> dict[str, str]:
    errors: dict[str, str] = {}
    for field_name in ("start_date", "end_date"):
        value = getattr(filters, field_name)
        if value:
            try:
                _utc_boundary(value, next_day=field_name == "end_date")
            except (ValueError, OverflowError):
                logger.warning(
                    "Pending request filter rejected: field=%s reason=invalid_date_boundary",
                    field_name,
                )
                errors[field_name] = "Enter a valid date in YYYY-MM-DD format."
    if (
        filters.start_date
        and filters.end_date
        and "start_date" not in errors
        and "end_date" not in errors
        and filters.start_date > filters.end_date
    ):
        errors["end_date"] = "End date must be on or after start date."
    if filters.zip_code and not valid_zip(filters.zip_code):
        errors["zip_code"] = "Enter exactly five ZIP digits."
    if filters.role and not valid_role(filters.role):
        errors["role"] = "Select a supported role."
    return errors


def management_conditions(filters: PendingFilters) -> list[Any]:
    conditions: list[Any] = []
    if filters.zip_code:
        conditions.append(
            col(Account.user_id).in_(
                select(Address.user_id).where(col(Address.zip_code) == filters.zip_code)
            )
        )
    if filters.start_date or filters.end_date:
        submitted = select(ProfileRequest.applicant_user_id).where(
            col(ProfileRequest.request_status) == "Pending"
        )
        if filters.start_date:
            submitted = submitted.where(
                col(ProfileRequest.submitted_at) >= _utc_boundary(filters.start_date)
            )
        if filters.end_date:
            submitted = submitted.where(
                col(ProfileRequest.submitted_at)
                < _utc_boundary(filters.end_date, next_day=True)
            )
        conditions += [
            col(Account.account_status) == "Pending",
            col(Account.user_id).in_(submitted),
        ]
    return conditions


@dataclass(frozen=True)
class AccountExtras:
    zip_code: str | None = None
    request_id: int | None = None
    submitted_at: datetime | None = None


def account_extras(user_ids: list[int]) -> dict[int, AccountExtras]:
    if not user_ids:
        return {}
    rows = DBService.execute(
        select(
            col(Account.user_id),
            col(Address.zip_code),
            col(ProfileRequest.request_id),
            col(ProfileRequest.submitted_at),
        )
        .select_from(Account)
        .outerjoin(Address, col(Address.user_id) == col(Account.user_id))
        .outerjoin(
            ProfileRequest,
            and_(
                col(ProfileRequest.applicant_user_id) == col(Account.user_id),
                col(ProfileRequest.request_status) == "Pending",
            ),
        )
        .where(col(Account.user_id).in_(user_ids))
    ).all()
    return {row[0]: AccountExtras(row[1], row[2], row[3]) for row in rows}
