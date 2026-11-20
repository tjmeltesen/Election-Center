"""Role-Based Access Control (RBAC) service.

Defines the roles, permissions, and authorization check utilities.
"""

from http import HTTPStatus

from controllers.base.rendering import render_page
from controllers.base.response import Response
from services.security.submissionValidation import ALLOWED_ROLES
from services.logger import get_logger

logger = get_logger(__name__)


def check_permission(
    user_role: str | None, required_roles: set[str]
) -> Response | None:
    """Check a account role: None if allowed, otherwise 401 or 403."""
    if not user_role:
        logger.warning(
            "Authorization rejected: status=401 reason=missing_invalid_or_expired_session"
        )
        return render_page(
            "common/message.html",
            title="401 Unauthorized",
            status=HTTPStatus.UNAUTHORIZED,
            heading="401 Unauthorized",
            message="Authentication required.",
        )

    if user_role in ALLOWED_ROLES and user_role in required_roles:
        return None

    logger.warning("Authorization rejected: status=403 reason=role_not_permitted")
    return render_page(
        "common/message.html",
        title="403 Forbidden",
        status=HTTPStatus.FORBIDDEN,
        heading="403 Forbidden",
        message="Access denied for your role.",
    )
