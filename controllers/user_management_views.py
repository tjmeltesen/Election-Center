"""Typed JSON page state for the browser-rendered UI."""

from dataclasses import asdict, dataclass, field
from http import HTTPStatus
from urllib.parse import parse_qs, urlencode

from controllers.base.response import Response
from models.reviews.pending_requests import AccountExtras
from models.users.account import ACCOUNT_PAGE_SIZE, Account


from controllers.base.presentation import view_response

NOTICES = {
    "saved": "Account change saved.",
    "unchanged": "Nothing changed.",
    "assigned": "Poll Manager assigned to the precinct.",
    "unassigned": "Poll Manager removed from their precinct.",
}


@dataclass
class SearchQuery:
    """Normalized management filters and their navigation URLs."""

    q: str = ""
    role: str = ""
    status: str = ""
    start_date: str = ""
    end_date: str = ""
    zip_code: str = ""

    def __post_init__(self) -> None:
        for name, value in asdict(self).items():
            setattr(self, name, value.strip())

    @property
    def is_filtered(self) -> bool:
        return any(asdict(self).values())

    def encoded(self, **extra: str | int) -> str:
        return urlencode({**asdict(self), **extra})

    def url(self, path: str, **extra: str | int) -> str:
        """Return a URL retaining filters and supplied page/account identifiers."""
        return f"{path}?{self.encoded(**extra)}"

    @classmethod
    def from_encoded(cls, text: str) -> tuple["SearchQuery", str]:
        values = {
            key: items[0] for key, items in parse_qs(text[:2000]).items() if items
        }
        query = cls(**{name: values.get(name, "") for name in asdict(cls())})
        return query, values.get("page", "1")


@dataclass
class AccountPage:
    """View-only pagination metadata around concrete Account instances."""

    accounts: list[Account] = field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = ACCOUNT_PAGE_SIZE
    extras: dict[int, AccountExtras] = field(default_factory=dict)
    precincts: list[tuple[int, str]] = field(default_factory=list)

    @property
    def pages(self) -> int:
        return max(1, (self.total + self.page_size - 1) // self.page_size)

    @property
    def first(self) -> int:
        return (self.page - 1) * self.page_size + 1 if self.accounts else 0

    @property
    def last(self) -> int:
        return self.first + len(self.accounts) - 1 if self.accounts else 0


@dataclass
class AccountListView:
    query: SearchQuery
    result: AccountPage = field(default_factory=AccountPage)
    message: str = ""
    notice: str = ""
    retry_url: str = ""
    title: str = "User management"
    errors: dict[str, str] = field(default_factory=dict)
    role_csrf_token: str = ""
    status_csrf_token: str = ""
    precinct_csrf_token: str = ""
    viewer_role: str = "Administrator"

    @property
    def can_assign_precincts(self) -> bool:
        return self.viewer_role == "Administrator"

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        if not self.message and self.notice:
            self.message = NOTICES.get(self.notice, "")
        return view_response(self, status)


@dataclass
class AccountDetailView:
    back_url: str
    account: Account | None = None
    message: str = ""
    retry_url: str = ""
    title: str = "Manage account"
    resend_user_id: int | None = None
    csrf_token: str = ""
    role_csrf_token: str = ""
    status_csrf_token: str = ""
    viewer_role: str = "Administrator"

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        return view_response(self, status)
