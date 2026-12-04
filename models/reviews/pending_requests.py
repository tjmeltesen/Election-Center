"""Validated, role-scoped reads of existing profile approval requests."""

import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta
from models.users.account import Account
from models.users.address import Address
from models.dbservice import DBService
from models.reviews.profile_request import ProfileRequest
from models.users.role import Role
from models.users.user import User
from services.logger import get_logger
from services.security.submissionValidation import valid_role, valid_zip
from sqlmodel import col, func, select
from typing import Any
from urllib.parse import urlencode

PAGE_SIZE = 25
REVIEWER_ROLES = {"Administrator", "Poll Manager"}
logger = get_logger(__name__)


@dataclass
class PendingFilters:
    q: str = ""
    start_date: str = ""
    end_date: str = ""
    zip_code: str = ""
    role: str = ""

    def __post_init__(self) -> None:
        for field_name, value in asdict(self).items():
            setattr(self, field_name, value.strip())

    @property
    def is_filtered(self) -> bool:
        return any(asdict(self).values())

    def url(self, path: str = "/requests/pending", **extra: str | int) -> str:
        return f"{path}?{urlencode({**asdict(self), **extra})}"


@dataclass
class PendingRequest:
    request_id: int
    name: str
    submitted_at: datetime
    zip_code: str | None
    role_name: str


@dataclass
class PendingRequestPage:
    requests: list[PendingRequest] = field(default_factory=list)
    total: int = 0
    queue_total: int = 0
    page: int = 1
    page_size: int = PAGE_SIZE

    @property
    def pages(self) -> int:
        return (self.total + self.page_size - 1) // self.page_size

    @property
    def first(self) -> int:
        return (self.page - 1) * self.page_size + 1

    @property
    def last(self) -> int:
        return self.first + len(self.requests) - 1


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


def _filter_conditions(filters: PendingFilters) -> list[Any]:
    conditions: list[Any] = []
    if filters.q:
        conditions.append(func.locate(func.lower(filters.q), func.lower(User.name)) > 0)
    if filters.start_date:
        conditions.append(
            col(ProfileRequest.submitted_at) >= _utc_boundary(filters.start_date)
        )
    if filters.end_date:
        conditions.append(
            col(ProfileRequest.submitted_at)
            < _utc_boundary(filters.end_date, next_day=True)
        )
    if filters.zip_code:
        conditions.append(col(Address.zip_code) == filters.zip_code)
    if filters.role:
        conditions.append(col(Role.role_name) == filters.role)
    return conditions


def _request_query(*columns: Any) -> Any:
    return (
        select(*columns)
        .select_from(ProfileRequest)
        .join(ProfileRequest.applicant)
        .join(Account.role)
        .join(Account.user)
        .outerjoin(Account.address)
    )


def list_pending_requests(
    filters: PendingFilters, reviewer_role: str, page: int = 1
) -> PendingRequestPage:
    if reviewer_role not in REVIEWER_ROLES or (
        reviewer_role == "Poll Manager"
        and filters.role in {"Administrator", "Poll Manager"}
    ):
        raise PermissionError("Access denied for your role.")
    if validate_filters(filters) or page < 1:
        raise ValueError("Correct the request filters and page.")
    roles = (
        ("Voter",)
        if reviewer_role == "Poll Manager"
        else ("Administrator", "Poll Manager", "Voter")
    )
    eligible = [
        col(ProfileRequest.request_status) == "Pending",
        col(Account.account_status) == "Pending",
        col(Role.role_name).in_(roles),
    ]
    conditions = [*eligible, *_filter_conditions(filters)]
    with DBService.transaction():
        queue_total = DBService.execute(
            _request_query(func.count()).where(*eligible)
        ).one()
        total = (
            DBService.execute(_request_query(func.count()).where(*conditions)).one()
            if filters.is_filtered
            else queue_total
        )
        page = min(page, max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE))
        rows = DBService.execute(
            _request_query(
                ProfileRequest.request_id,
                User.name,
                ProfileRequest.submitted_at,
                col(Address.zip_code).label("zip_code"),
                Role.role_name,
            )
            .where(*conditions)
            .order_by(ProfileRequest.submitted_at, ProfileRequest.request_id)
            .limit(PAGE_SIZE)
            .offset((page - 1) * PAGE_SIZE)
        ).all()
    return PendingRequestPage(
        requests=[PendingRequest(**row._mapping) for row in rows],
        total=total,
        queue_total=queue_total,
        page=page,
    )
