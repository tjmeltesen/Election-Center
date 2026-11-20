"""Safe account directory queries and the data used to render them."""

from dataclasses import asdict, dataclass, field
from urllib.parse import urlencode

from models.dbservice import DBService

PAGE_SIZE = 25

_MANAGEMENT_FROM = (
    "FROM account AS a JOIN role AS r ON r.role_id = a.role_id "
    "JOIN user_record AS ur ON ur.user_id = a.user_id"
)
_MANAGEMENT_SELECT = (
    "SELECT a.user_id, ur.name, ur.email, r.role_name, a.account_status "
    f"{_MANAGEMENT_FROM}"
)


@dataclass
class SearchQuery:
    q: str = ""
    role: str = ""
    status: str = ""

    def __post_init__(self) -> None:
        self.q, self.role, self.status = (
            self.q.strip(),
            self.role.strip(),
            self.status.strip(),
        )

    @property
    def is_filtered(self) -> bool:
        return bool(self.q or self.role or self.status)

    def url(self, path: str, **extra: str | int) -> str:
        return f"{path}?{urlencode({**asdict(self), **extra})}"


@dataclass
class AccountSummary:
    user_id: int
    name: str
    email: str
    role_name: str
    account_status: str


@dataclass
class AccountPage:
    accounts: list[AccountSummary] = field(default_factory=list)
    total: int = 0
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
        return self.first + len(self.accounts) - 1


def _management_filter(
    search_text: str, role: str, status: str
) -> tuple[str, tuple[str, ...]]:
    """Build SQL predicates while keeping all submitted values parameterized."""
    conditions: list[str] = []
    parameters: list[str] = []
    if search_text:
        # LOCATE treats %, _ and backslashes literally, unlike a LIKE pattern.
        search_conditions = [
            "LOCATE(LOWER(%s), LOWER(ur.name)) > 0",
            "LOCATE(LOWER(%s), LOWER(ur.email)) > 0",
        ]
        parameters.extend((search_text, search_text))
        if search_text.isascii() and search_text.isdecimal():
            search_conditions.append("a.user_id = %s")
            parameters.append(search_text)
        conditions.append(f"({' OR '.join(search_conditions)})")
    if role:
        conditions.append("r.role_name = %s")
        parameters.append(role)
    if status:
        conditions.append("a.account_status = %s")
        parameters.append(status)
    where_clause = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    return where_clause, tuple(parameters)


def list_for_management(
    *, q: str = "", role: str = "", status: str = "", page: int = 1
) -> AccountPage:
    """Read a filtered page of safe summaries and its count."""
    where_clause, parameters = _management_filter(q, role, status)
    count_row = DBService.get_row(
        f"SELECT COUNT(*) AS total {_MANAGEMENT_FROM}{where_clause}", parameters
    )
    if count_row is None:
        raise RuntimeError("Account count query returned no result")
    total = count_row["total"]
    last_page = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(1, min(page, last_page))
    rows = DBService.get_rows(
        f"{_MANAGEMENT_SELECT}{where_clause} ORDER BY a.user_id ASC LIMIT %s OFFSET %s",
        (*parameters, PAGE_SIZE, (page - 1) * PAGE_SIZE),
    )
    accounts = [AccountSummary(**row) for row in rows]
    return AccountPage(accounts=accounts, total=total, page=page)


def get_management_summary(user_id: int) -> AccountSummary | None:
    """Fetch current summary values without loading credentials or personal records."""
    row = DBService.get_row(f"{_MANAGEMENT_SELECT} WHERE a.user_id = %s", (user_id,))
    return AccountSummary(**row) if row is not None else None
