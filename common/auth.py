"""Role-based access control decorators for Django views."""

from collections.abc import Callable
from functools import wraps
from http import HTTPStatus
from typing import Any

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render

ALLOWED_ROLES = frozenset({"Administrator", "Poll Manager", "Voter"})


def _wants_json(request: HttpRequest) -> bool:
    return "application/json" in request.headers.get("Accept", "")


def role_required(*roles: str) -> Callable[..., Any]:
    """Require an authenticated, approved user without pending password setup."""
    allowed = frozenset(roles) if roles else ALLOWED_ROLES

    def decorator(view_func: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
        @wraps(view_func)
        def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            user = getattr(request, "user", None)
            if user is None or not user.is_authenticated:
                if _wants_json(request):
                    return JsonResponse(
                        {"error": "Authentication required."},
                        status=HTTPStatus.UNAUTHORIZED,
                    )
                return redirect("/login_form.html")
            if user.account_status != "Approved":
                if _wants_json(request):
                    return JsonResponse(
                        {"error": "Account is not approved."},
                        status=HTTPStatus.FORBIDDEN,
                    )
                return render(
                    request,
                    "all/message.html",
                    {
                        "title": "Access Denied",
                        "message": "Your account is not currently approved.",
                    },
                    status=HTTPStatus.FORBIDDEN,
                )
            if user.must_change_password:
                return redirect("/password-setup")
            if user.role not in allowed:
                if _wants_json(request):
                    return JsonResponse(
                        {"error": "Access denied."},
                        status=HTTPStatus.FORBIDDEN,
                    )
                return render(
                    request,
                    "all/message.html",
                    {
                        "title": "Access Denied",
                        "message": "You do not have permission to access this page.",
                    },
                    status=HTTPStatus.FORBIDDEN,
                )
            return view_func(request, *args, **kwargs)

        return wrapped

    return decorator
