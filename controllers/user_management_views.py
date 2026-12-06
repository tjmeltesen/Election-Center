"""Typed JSON page state for the browser-rendered UI."""

from dataclasses import asdict, dataclass, field
from http import HTTPStatus
from urllib.parse import urlencode

from controllers.base.response import Response
from models.users.account import ACCOUNT_PAGE_SIZE, Account


from controllers.base.presentation import view_response


@dataclass
class SearchQuery:
    """Normalized management filters and their navigation URLs."""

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
        """Return a URL retaining filters and supplied page/account identifiers."""
        return f"{path}?{urlencode({**asdict(self), **extra})}"


@dataclass
class AccountPage:
    """View-only pagination metadata around concrete Account instances."""

    accounts: list[Account] = field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = ACCOUNT_PAGE_SIZE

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
    retry_url: str = ""
    title: str = "User management"

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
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

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        return view_response(self, status)
