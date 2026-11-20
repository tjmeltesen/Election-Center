"""Validated, role-scoped reads of existing profile approval requests."""

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta, timezone
import re
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from models.dbservice import DBService, Params
from services.logger import get_logger
from services.security.submissionValidation import valid_role, valid_zip

PAGE_SIZE = 25
APPLICATION_TIMEZONE = ZoneInfo("America/Chicago")
REVIEWER_ROLES = {"Administrator", "Poll Manager"}
_REQUEST_FROM = (
    "FROM profile_request AS pr "
    "JOIN account AS a ON a.user_id = pr.applicant_user_id "
    "JOIN role AS r ON r.role_id = a.role_id "
    "JOIN user_record AS ur ON ur.user_id = a.user_id "
    "LEFT JOIN address AS ad ON ad.user_id = a.user_id"
)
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
    local_midnight = datetime.combine(day, time.min, APPLICATION_TIMEZONE)
    # DBService sets every MySQL connection to UTC. DATETIME values are naive.
    return local_midnight.astimezone(timezone.utc).replace(tzinfo=None)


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


def _visibility(reviewer_role: str) -> tuple[str, Params]:
    if reviewer_role == "Poll Manager":
        return "r.role_name = %s", ("Voter",)
    return "r.role_name IN (%s, %s, %s)", (
        "Administrator",
        "Poll Manager",
        "Voter",
    )


def _filter_conditions(filters: PendingFilters) -> tuple[list[str], Params]:
    conditions: list[str] = []
    parameters: list[str | datetime] = []
    if filters.q:
        conditions.append("LOCATE(LOWER(%s), LOWER(ur.name)) > 0")
        parameters.append(filters.q)
    if filters.start_date:
        conditions.append("pr.submitted_at >= %s")
        parameters.append(_utc_boundary(filters.start_date))
    if filters.end_date:
        conditions.append("pr.submitted_at < %s")
        parameters.append(_utc_boundary(filters.end_date, next_day=True))
    if filters.zip_code:
        conditions.append("ad.zip = %s")
        parameters.append(filters.zip_code)
    if filters.role:
        conditions.append("r.role_name = %s")
        parameters.append(filters.role)
    return conditions, tuple(parameters)


def list_pending_requests(
    filters: PendingFilters, reviewer_role: str, page: int = 1
) -> PendingRequestPage:
    """Apply role visibility before searching, counting, and paging."""
    if reviewer_role not in REVIEWER_ROLES or (
        reviewer_role == "Poll Manager"
        and filters.role in {"Administrator", "Poll Manager"}
    ):
        raise PermissionError("Access denied for your role.")
    if validate_filters(filters) or page < 1:
        raise ValueError("Correct the request filters and page.")
    visibility, visibility_parameters = _visibility(reviewer_role)
    eligibility = (
        "pr.request_status = %s AND a.account_status = %s " f"AND {visibility}"
    )
    parameters = ("Pending", "Pending", *visibility_parameters)
    conditions, filter_parameters = _filter_conditions(filters)
    filtered_where = eligibility
    if conditions:
        filtered_where = f"{eligibility} AND {' AND '.join(conditions)}"
    queue_count = DBService.get_row(
        f"SELECT COUNT(*) AS total {_REQUEST_FROM} WHERE {eligibility}",
        parameters,
    )
    if queue_count is None:
        raise RuntimeError("Pending queue count returned no result")
    queue_total = int(queue_count["total"])
    total = queue_total
    if conditions:
        filtered_count = DBService.get_row(
            f"SELECT COUNT(*) AS total {_REQUEST_FROM} WHERE {filtered_where}",
            (*parameters, *filter_parameters),
        )
        if filtered_count is None:
            raise RuntimeError("Pending filtered count returned no result")
        total = int(filtered_count["total"])
    page = min(page, max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE))
    rows = DBService.get_rows(
        "SELECT pr.request_id, ur.name, pr.submitted_at, "
        "ad.zip AS zip_code, r.role_name "
        f"{_REQUEST_FROM} WHERE {filtered_where} "
        "ORDER BY pr.submitted_at ASC, pr.request_id ASC LIMIT %s OFFSET %s",
        (*parameters, *filter_parameters, PAGE_SIZE, (page - 1) * PAGE_SIZE),
    )
    requests = [PendingRequest(**row) for row in rows]
    return PendingRequestPage(
        requests=requests, total=total, queue_total=queue_total, page=page
    )
