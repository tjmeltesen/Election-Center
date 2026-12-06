"""Typed JSON page state for the browser-rendered UI."""

from dataclasses import dataclass
from http import HTTPStatus

from controllers.base.response import Response


from controllers.base.presentation import view_response


@dataclass
class RecoveryRequestView:
    message: str = ""
    identifier: str = ""

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        return view_response(self, status)


@dataclass
class CodeConfirmationView:
    message: str = ""

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        return view_response(self, status)


@dataclass
class NewPasswordView:
    message: str = ""

    def render(self, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
        return view_response(self, status)
