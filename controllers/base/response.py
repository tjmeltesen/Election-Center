from dataclasses import dataclass, field
from typing import Optional
from http import HTTPStatus


# General Response class for all controllers
@dataclass
class Response:
    """
    Response class for all controllers
    status: HTTPStatus - The HTTP status code to return
    body: bytes - The body of the response
    location: Optional[str] - The location to redirect to
    headers: Optional[dict[str, str]] - Extra response headers
    message: Optional[str] - The message to return
    """

    status: HTTPStatus = HTTPStatus.OK
    body: bytes = b""
    location: Optional[str] = None
    headers: Optional[dict[str, str]] = None
    message: Optional[str] = None
    cookies: list[str] = field(default_factory=list)
