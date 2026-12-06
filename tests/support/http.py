"""Simulated HTTP request and response for testing."""

from io import BytesIO
import json
from typing import Any
from unittest import mock
from urllib.parse import urlencode

from handler import ElectionServerHandler


def page_data(body: bytes | str) -> dict[str, Any]:
    """Read page data from either a JSON response or its browser entry document."""
    text = body.decode("utf-8") if isinstance(body, bytes) else body
    marker = '<script id="page-data" type="application/json">'
    if marker in text:
        text = text.split(marker, 1)[1].split("</script>", 1)[0]
    return json.loads(text)["data"]


def simulate_request(
    method: str,
    path: str,
    fields: dict[str, Any] | str | bytes | None = None,
    cookie: str | None = None,
    *,
    accept: str | None = None,
    content_type: str | None = None,
) -> tuple[int, list[tuple[str, str]], bytes]:
    handler = ElectionServerHandler.__new__(ElectionServerHandler)
    if isinstance(fields, bytes):
        data = fields
    else:
        data = (fields if isinstance(fields, str) else urlencode(fields or {})).encode(
            "utf-8"
        )
    handler.path = path
    headers = {"Content-Length": str(len(data))}
    if content_type:
        headers["Content-Type"] = content_type
    if cookie:
        headers["Cookie"] = cookie
    if accept:
        headers["Accept"] = accept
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
