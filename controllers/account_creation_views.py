"""Typed JSON page state for the browser-rendered UI."""

from dataclasses import dataclass, field
from http import HTTPStatus

from controllers.base.response import Response
from services.internal.accountService import AccountCreationResult


from controllers.base.presentation import view_response
from controllers.base.view_helpers import message_response


@dataclass
class AccountCreationView:
    csrf_token: str
    account: dict[str, object] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    viewer_role: str = "Administrator"

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        return view_response(self, status)


@dataclass
class AccountCreationResultView:
    result: AccountCreationResult
    csrf_token: str
    heading: str = "Account created"
    viewer_role: str = "Administrator"

    def render(self, status: HTTPStatus | None = HTTPStatus.CREATED) -> Response:
        return view_response(self, status)


@dataclass
class PasswordSetupView:
    csrf_token: str
    message: str = "Choose a new password before using your account."

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        return view_response(self, status)
