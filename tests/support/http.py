"""Simulated HTTP request and response for testing."""

from io import BytesIO
from typing import Any
from unittest import mock
from urllib.parse import urlencode

from handler import ElectionServerHandler


def simulate_request(
    method: str,
    path: str,
    fields: dict[str, Any] | str | None = None,
    cookie: str | None = None,
) -> tuple[int, list[tuple[str, str]], bytes]:
    handler = ElectionServerHandler.__new__(ElectionServerHandler)
    data = (fields if isinstance(fields, str) else urlencode(fields or {})).encode(
        "utf-8"
    )
    handler.path = path
    headers = {"Content-Length": str(len(data))}
    if cookie:
        headers["Cookie"] = cookie
    handler.headers = headers  # type: ignore[assignment]
    handler.rfile = BytesIO(data)
    handler.wfile = BytesIO()
    handler.send_response = mock.Mock()  # type: ignore[method-assign]
    handler.send_header = mock.Mock()  # type: ignore[method-assign]
    handler.end_headers = mock.Mock()  # type: ignore[method-assign]
    handler.command = method
    handler.request_version = "HTTP/1.1"
    handler.log_error = mock.Mock()  # type: ignore[method-assign]

    getattr(handler, f"do_{method}")()
    return (
        handler.send_response.call_args.args[0],
        [call.args for call in handler.send_header.call_args_list],
        handler.wfile.getvalue(),
    )
