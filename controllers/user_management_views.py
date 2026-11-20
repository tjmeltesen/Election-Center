"""Dataclass page state with HTML kept in editable string.Template partials."""

from dataclasses import asdict, dataclass, field
from html import escape
from http import HTTPStatus

from controllers.base.response import Response
from controllers.base.navigation import account_navigation
from controllers.base.rendering import render_page, template
from controllers.base.view_helpers import navigation_link, select_options
from controllers.account_creation_views import resend_form
from models.user_management import AccountPage, AccountSummary, SearchQuery
from services.security.submissionValidation import ALLOWED_ROLES, ALLOWED_STATUSES


def _escaped(account: AccountSummary) -> dict[str, str]:
    return {key: escape(str(value)) for key, value in asdict(account).items()}


def _pagination(query: SearchQuery, result: AccountPage) -> str:
    if not result.total:
        return ""
    return template("user_management/pagination.html").substitute(
        page=result.page,
        pages=result.pages,
        previous=navigation_link(
            "previous-page",
            "Previous",
            query.url("/users", page=result.page - 1) if result.page > 1 else "",
        ),
        next=navigation_link(
            "next-page",
            "Next",
            (
                query.url("/users", page=result.page + 1)
                if result.page < result.pages
                else ""
            ),
        ),
    )


def _account_rows(query: SearchQuery, result: AccountPage) -> str:
    row_template = template("user_management/row.html")
    return "".join(
        row_template.substitute(
            **_escaped(account),
            manage_url=escape(
                query.url("/users/account", page=result.page, user_id=account.user_id)
            ),
        )
        for account in result.accounts
    )


def _list_message(query: SearchQuery, result: AccountPage) -> str:
    if result.total:
        return f"Showing {result.first}-{result.last} of {result.total}"
    return "No matching accounts" if query.is_filtered else "No accounts available"


@dataclass
class AccountListView:
    query: SearchQuery
    result: AccountPage = field(default_factory=AccountPage)
    message: str = ""
    retry_url: str = ""
    title: str = "User management"

    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        query, result = self.query, self.result
        return render_page(
            "user_management.html",
            navigation=account_navigation("users", "Administrator"),
            status=status,
            title=escape(self.title),
            q=escape(query.q),
            role_options=select_options(ALLOWED_ROLES, query.role, "All roles"),
            status_options=select_options(
                ALLOWED_STATUSES, query.status, "All statuses"
            ),
            message=escape(self.message or _list_message(query, result)),
            accounts=_account_rows(query, result),
            pagination=_pagination(query, result),
            retry=navigation_link("retry-accounts", "Retry", self.retry_url),
        )


@dataclass
class AccountDetailView:
    back_url: str
    account: AccountSummary | None = None
    message: str = ""
    retry_url: str = ""
    title: str = "Manage account"
    resend_user_id: int | None = None
    csrf_token: str = ""
    role_csrf_token: str = ""
    status_csrf_token: str = ""

    def change_forms(self) -> str:
        account = self.account
        if (
            account is None
            or account.account_status not in {"Approved", "Suspended"}
            or not self.role_csrf_token
            or not self.status_csrf_token
        ):
            return ""
        return template("user_management/change_forms.html").substitute(
            user_id=account.user_id,
            role_csrf_token=escape(self.role_csrf_token),
            status_csrf_token=escape(self.status_csrf_token),
            role_options=select_options(
                ALLOWED_ROLES, account.role_name, "Select role"
            ),
            status_options=select_options(
                {"Approved", "Suspended"}, account.account_status, "Select status"
            ),
        )

    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        summary = (
            template("user_management/summary.html").substitute(_escaped(self.account))
            if self.account
            else ""
        )
        return render_page(
            "user_account.html",
            navigation=account_navigation("users", "Administrator"),
            status=status,
            title=escape(self.title),
            back_url=escape(self.back_url),
            message=escape(self.message),
            summary=summary,
            change_forms=self.change_forms(),
            retry=navigation_link("retry-account", "Retry", self.retry_url),
            resend=(
                resend_form(self.resend_user_id, self.csrf_token)
                if self.resend_user_id is not None
                else ""
            ),
        )
