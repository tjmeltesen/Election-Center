"""Common JSON messages for browser views."""

from http import HTTPStatus

from controllers.base.rendering import page_response
from controllers.base.response import Response


def message_response(message: str, status: HTTPStatus) -> Response:
    return page_response(
        "message", {"title": status.phrase, "message": message}, status=status
    )
