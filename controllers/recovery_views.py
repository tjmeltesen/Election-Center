"""Recovery page data contains display state, never passwords or recovery secrets."""

from dataclasses import dataclass
from html import escape
from http import HTTPStatus

from controllers.base.rendering import render_page
from controllers.base.response import Response


@dataclass
class RecoveryRequestView:
    message: str = ""
    identifier: str = ""

    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        return render_page(
            "recovery.html",
            status=status,
            message=escape(self.message),
            identifier=escape(self.identifier),
        )


@dataclass
class CodeConfirmationView:
    message: str = ""

    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        return render_page(
            "code_confirmation.html",
            status=status,
            message=escape(self.message),
        )


@dataclass
class NewPasswordView:
    message: str = ""

    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        return render_page(
            "new_password.html",
            status=status,
            message=escape(self.message),
        )
