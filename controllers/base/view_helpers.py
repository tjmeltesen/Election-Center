"""Common JSON messages for browser views."""

from http import HTTPStatus

from controllers.base.rendering import page_response
from controllers.base.response import Response


def message_response(message: str, status: HTTPStatus) -> Response:
    return page_response(
        "message", {"title": status.phrase, "message": message}, status=status
    )


def session_role(session_token: str | None) -> str:
    """Return the signed-in user's role for page state, or '' when unknown."""
    from services.logger import get_logger
    from services.security import session

    try:
        viewer = session.get_session(session_token)
    except Exception:
        get_logger(__name__).exception("Session role lookup failed")
        viewer = None
    return str(viewer["role_name"]) if viewer else ""
