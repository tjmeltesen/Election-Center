"""Django views for public auth, recovery, profile settings, reviews, and user/voter management."""

from __future__ import annotations

import logging
from http import HTTPStatus
from typing import Any
from urllib.parse import parse_qs, urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login as django_login
from django.contrib.auth import logout as django_logout
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_sameorigin

from accounts.document_storage import read_document
from accounts.models import (
    Account,
    AccountRole,
    AccountStatus,
    Address,
    IdentificationEvidence,
    ProfileRequest,
    RequestStatus,
)
from accounts.services import (
    AccountValidationError,
    AuthenticationError,
    ReviewConflict,
    authenticate_account,
    change_role,
    change_status,
    complete_password_setup,
    create_managed_account,
    decide_profile_request,
    get_voter_profile,
    list_accounts_for_management,
    register_voter,
    resend_temp_credentials,
    reset_password_from_recovery,
    search_voters,
    start_recovery,
    update_own_profile,
    verify_recovery_code,
)
from common.auth import role_required
from common.validators import CARRIER_DOMAINS, parse_positive_int
from geography.models import City, County, Precinct, State
from geography.services import (
    PrecinctError,
    assign_precinct_manager,
    precinct_choices,
    unassign_precinct_manager,
)

logger = logging.getLogger(__name__)

_RECOVERY_COOKIE = "recovery_token"
_RECOVERY_MAX_AGE = 600
_SETUP_SESSION_KEY = "_setup_user_id"

_DOCUMENT_CONTENT_TYPES = {
    "application/pdf": "application/pdf",
    "image/jpeg": "image/jpeg",
    "image/png": "image/png",
}

_ACCOUNT_FILTERS = ("q", "role", "status", "start_date", "end_date", "zip_code")
_VOTER_FILTERS = (
    "name",
    "voter_id",
    "min_age",
    "max_age",
    "state_id",
    "county_id",
    "city_id",
    "zip",
    "precinct_id",
    "status",
)
_VOTER_QUERY_KEYS = (*_VOTER_FILTERS, "sort", "dir", "page")
_VOTER_FILTER_LABELS = {
    "name": "Name",
    "voter_id": "Voter ID",
    "min_age": "Minimum age",
    "max_age": "Maximum age",
    "state_id": "State",
    "county_id": "County",
    "city_id": "City",
    "zip": "ZIP code",
    "precinct_id": "Precinct",
    "status": "Registration status",
}
_VOTER_COLUMNS = (
    ("voter_id", "Voter ID"),
    ("name", "Name"),
    ("zip", "ZIP code"),
    ("precinct", "Precinct"),
    ("status", "Registration status"),
)
_NOTIFICATION_MESSAGES = {
    "sent": (
        "Temporary-password email submitted. "
        "The owner must change the password before using the account."
    ),
    "failed": "The account is saved, but its email could not be sent. You can resend it.",
    "superseded": "Credentials have changed. No older password was sent.",
}


def _carrier_choices() -> list[tuple[str, str]]:
    return [(key, key.replace("_", " ")) for key in sorted(CARRIER_DOMAINS)]


def _status_pill_class(status: str) -> str:
    return {
        AccountStatus.APPROVED: "green",
        AccountStatus.PENDING: "amber",
        AccountStatus.DENIED: "red",
        AccountStatus.SUSPENDED: "red",
    }.get(status, "")


def _no_store_redirect(location: str) -> HttpResponse:
    response = redirect(location)
    response["Cache-Control"] = "no-store"
    return response


def _render_message(
    request: HttpRequest,
    *,
    title: str,
    message: str = "",
    notice_message: str = "",
    status: int = HTTPStatus.OK,
    back_url: str = "/home",
    back_label: str = "Back",
    resend_user_id: int | None = None,
) -> HttpResponse:
    context: dict[str, Any] = {
        "title": title,
        "message": message,
        "back_url": back_url,
        "back_label": back_label,
        "resend_user_id": resend_user_id,
    }
    if notice_message:
        context["notice_message"] = notice_message
    return render(request, "all/message.html", context, status=status)


def _approved_user(user: Any) -> bool:
    return bool(
        user is not None
        and getattr(user, "is_authenticated", False)
        and user.account_status == AccountStatus.APPROVED
        and not user.must_change_password
    )


def _assignable_roles(actor: Account) -> list[str]:
    if actor.role == AccountRole.ADMINISTRATOR:
        return list(AccountRole.values)
    return [AccountRole.VOTER]


def _can_manage_target(actor: Account, target_role: str) -> bool:
    return actor.role == AccountRole.ADMINISTRATOR or target_role == AccountRole.VOTER


def _build_url(path: str, params: dict[str, Any]) -> str:
    clean = {k: str(v) for k, v in params.items() if v not in (None, "")}
    return f"{path}?{urlencode(clean)}" if clean else path


# ---------------------------------------------------------------------------
# Public pages & authentication
# ---------------------------------------------------------------------------


@never_cache
def index(request: HttpRequest) -> HttpResponse:
    """Render the civic landing page, or redirect active users to /home."""
    if _approved_user(request.user):
        return _no_store_redirect("/home")
    return render(request, "index.html")


def help_view(request: HttpRequest) -> HttpResponse:
    """Render the public help page."""
    return render(request, "all/help.html")


def voting_guide_view(request: HttpRequest) -> HttpResponse:
    """Render the public voting guide page."""
    return render(request, "all/voting-guide.html")


def not_found_view(request: HttpRequest, exception: Exception | None = None) -> HttpResponse:
    """Render the 404 message page."""
    return _render_message(
        request,
        title="404 Not Found",
        message="This page could not be found.",
        status=HTTPStatus.NOT_FOUND,
        back_url="/",
        back_label="Home",
    )


@never_cache
def login_form_view(request: HttpRequest) -> HttpResponse:
    """Render the login form."""
    return render(request, "all/sign-in.html")


@never_cache
def login_view(request: HttpRequest) -> HttpResponse:
    """Authenticate an account, routing temporary-password users to /password-setup."""
    if request.method != "POST":
        return _no_store_redirect("/login_form.html")

    email = request.POST.get("email", "")
    password = request.POST.get("password", "")
    try:
        user = authenticate_account(email, password)
    except AuthenticationError as exc:
        status = (
            HTTPStatus.UNAUTHORIZED
            if exc.code == "invalid_credentials"
            else HTTPStatus.FORBIDDEN
        )
        return render(
            request,
            "all/sign-in.html",
            {
                "errors": {"login": exc.message},
                "email": email if exc.code == "invalid_credentials" else "",
            },
            status=status,
        )

    if user.must_change_password:
        django_logout(request)
        request.session[_SETUP_SESSION_KEY] = user.pk
        return _no_store_redirect("/password-setup")

    request.session.pop(_SETUP_SESSION_KEY, None)
    django_login(
        request, user, backend="django.contrib.auth.backends.ModelBackend"
    )
    return _no_store_redirect("/home")


@never_cache
def logout_view(request: HttpRequest) -> HttpResponse:
    """Sign out and clear both normal and password-setup session state."""
    request.session.pop(_SETUP_SESSION_KEY, None)
    django_logout(request)
    return _no_store_redirect("/")


# ---------------------------------------------------------------------------
# Self-registration
# ---------------------------------------------------------------------------


@never_cache
def register_form_view(request: HttpRequest) -> HttpResponse:
    """Render the voter registration form."""
    return render(
        request,
        "all/register.html",
        {"carriers": _carrier_choices(), "form_data": {}},
    )


@never_cache
def register_view(request: HttpRequest) -> HttpResponse:
    """Validate and submit a Pending Voter registration with two ID documents."""
    if request.method != "POST":
        return redirect("/register_form.html")

    files = request.FILES.getlist("documents")
    try:
        register_voter(request.POST, files)
    except AccountValidationError as exc:
        return render(
            request,
            "all/register.html",
            {
                "errors": exc.errors,
                "carriers": _carrier_choices(),
                "form_data": request.POST,
            },
            status=exc.status,
        )
    except ValueError as exc:
        return render(
            request,
            "all/register.html",
            {
                "errors": {"documents": str(exc)},
                "carriers": _carrier_choices(),
                "form_data": request.POST,
            },
            status=HTTPStatus.BAD_REQUEST,
        )

    messages.success(
        request,
        "Registration submitted. Please wait for an administrator to review your application.",
    )
    return _no_store_redirect("/login_form.html")


# ---------------------------------------------------------------------------
# Password recovery & forced password setup
# ---------------------------------------------------------------------------


@never_cache
def recovery_view(request: HttpRequest) -> HttpResponse:
    """Render the password recovery request form."""
    return render(request, "all/recover.html")


@never_cache
def password_recovery_view(request: HttpRequest) -> HttpResponse:
    """Send a 6-digit recovery code and bind a recovery cookie."""
    if request.method != "POST":
        return redirect("/recovery.html")

    identifier = request.POST.get("identifier", "")
    try:
        token = start_recovery(identifier)
    except ValueError as exc:
        return render(
            request,
            "all/recover.html",
            {"errors": {"identifier": str(exc)}, "identifier": identifier},
            status=HTTPStatus.BAD_REQUEST,
        )

    response = _no_store_redirect("/code_confirmation.html")
    response.set_cookie(
        _RECOVERY_COOKIE,
        token,
        max_age=_RECOVERY_MAX_AGE,
        httponly=True,
        samesite="Strict",
        secure=settings.SESSION_COOKIE_SECURE,
    )
    return response


@never_cache
def code_confirmation_view(request: HttpRequest) -> HttpResponse:
    """Render the 6-digit recovery code confirmation form."""
    return render(request, "all/recover-verify.html")


@never_cache
def code_confirmation_submit_view(request: HttpRequest) -> HttpResponse:
    """Verify the submitted 6-digit recovery code against the cookie token."""
    if request.method != "POST":
        return redirect("/code_confirmation.html")

    token = request.COOKIES.get(_RECOVERY_COOKIE)
    code = request.POST.get("code", "")
    try:
        verify_recovery_code(token, code)
    except ValueError as exc:
        return render(
            request,
            "all/recover-verify.html",
            {"errors": {"code": str(exc)}},
            status=HTTPStatus.BAD_REQUEST,
        )
    return _no_store_redirect("/new_password.html")


@never_cache
def new_password_view(request: HttpRequest) -> HttpResponse:
    """Render the post-recovery password reset form."""
    return render(
        request,
        "all/recover-reset.html",
        {
            "page_title": "Choose a password",
            "heading": "Reset your password",
            "subheading": "Choose a new password for your account.",
            "form_action": "/new-password",
        },
    )


@never_cache
def new_password_submit_view(request: HttpRequest) -> HttpResponse:
    """Complete password reset from a verified recovery cookie."""
    if request.method != "POST":
        return redirect("/new_password.html")

    token = request.COOKIES.get(_RECOVERY_COOKIE)
    new_password = request.POST.get("new_password", "")
    confirm_password = request.POST.get("confirmed_password") or request.POST.get(
        "confirm_password", ""
    )
    try:
        reset_password_from_recovery(token, new_password, confirm_password)
    except ValueError as exc:
        return render(
            request,
            "all/recover-reset.html",
            {
                "page_title": "Choose a password",
                "heading": "Reset your password",
                "subheading": "Choose a new password for your account.",
                "form_action": "/new-password",
                "errors": {"password": str(exc)},
            },
            status=HTTPStatus.BAD_REQUEST,
        )

    messages.success(request, "Password updated. Sign in with your new password.")
    response = _no_store_redirect("/login_form.html")
    response.delete_cookie(_RECOVERY_COOKIE)
    return response


@never_cache
def password_setup_view(request: HttpRequest) -> HttpResponse:
    """Force temporary-password accounts to choose a new password before normal access."""
    setup_user_id = request.session.get(_SETUP_SESSION_KEY)
    setup_user = (
        Account.objects.filter(
            user_id=setup_user_id,
            account_status=AccountStatus.APPROVED,
            must_change_password=True,
        ).first()
        if setup_user_id
        else None
    )
    if setup_user is None:
        request.session.pop(_SETUP_SESSION_KEY, None)
        return _render_message(
            request,
            title="Password setup unavailable",
            message="Sign in with your temporary password to set up your account.",
            status=HTTPStatus.UNAUTHORIZED,
            back_url="/login_form.html",
            back_label="Sign in",
        )

    context = {
        "page_title": "Choose a password",
        "heading": "Choose a password",
        "subheading": "Choose a new password before using your account.",
        "form_action": "/password-setup",
    }
    if request.method != "POST":
        return render(request, "all/recover-reset.html", context)

    new_password = request.POST.get("new_password", "")
    confirm_password = request.POST.get("confirmed_password") or request.POST.get(
        "confirm_password", ""
    )
    try:
        complete_password_setup(setup_user, new_password, confirm_password)
    except ValueError as exc:
        return render(
            request,
            "all/recover-reset.html",
            {**context, "errors": {"password": str(exc)}},
            status=HTTPStatus.BAD_REQUEST,
        )

    request.session.pop(_SETUP_SESSION_KEY, None)
    messages.success(request, "Password updated. Sign in with your new password.")
    return _no_store_redirect("/login_form.html")


# ---------------------------------------------------------------------------
# Authenticated home & self-service profile
# ---------------------------------------------------------------------------


@never_cache
@role_required()
def home_view(request: HttpRequest) -> HttpResponse:
    """Render the role-specific dashboard for Administrator, Poll Manager, or Voter."""
    user: Account = request.user
    if user.role == AccountRole.ADMINISTRATOR:
        pending_requests = ProfileRequest.objects.filter(
            request_status=RequestStatus.PENDING,
            applicant__account_status=AccountStatus.PENDING,
            applicant__role=AccountRole.VOTER,
        ).select_related("applicant")
        return render(
            request,
            "admin/home.html",
            {
                "pending_count": pending_requests.count(),
                "pending_requests": list(pending_requests.order_by("submitted_at")[:5]),
            },
        )

    if user.role == AccountRole.POLL_MANAGER:
        precinct = (
            Precinct.objects.select_related("city", "profile")
            .filter(precinct_id=user.precinct_id)
            .first()
            if user.precinct_id
            else None
        )
        pending_qs = ProfileRequest.objects.filter(
            request_status=RequestStatus.PENDING,
            applicant__account_status=AccountStatus.PENDING,
            applicant__role=AccountRole.VOTER,
        ).select_related("applicant")
        precinct_pending = (
            pending_qs.filter(applicant__precinct_id=user.precinct_id)
            if user.precinct_id
            else pending_qs.none()
        )
        return render(
            request,
            "manager/home.html",
            {
                "precinct": precinct,
                "pending_count": precinct_pending.count(),
                "pending_requests": list(precinct_pending.order_by("submitted_at")[:5]),
            },
        )

    # Lazy import prevents circular dependency between accounts and voting.
    from voting.services import list_voter_elections

    elections = list_voter_elections(user)
    now = timezone.now()
    in_progress = [
        item for item in elections if item["start_date"] <= now < item["end_date"]
    ]
    upcoming = [item for item in elections if item["start_date"] > now]
    precinct = (
        Precinct.objects.select_related("city", "profile")
        .filter(precinct_id=user.precinct_id)
        .first()
        if user.precinct_id
        else None
    )
    return render(
        request,
        "voter/home.html",
        {
            "precinct": precinct,
            "in_progress": in_progress,
            "upcoming": upcoming,
        },
    )


def _profile_edit_context(
    user: Account,
    section: str,
    *,
    form_values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
) -> dict[str, Any]:
    address = Address.objects.filter(user=user).first()
    values = form_values or {}
    return {
        "section": section,
        "account": user,
        "address": address,
        "carrier_display": user.carrier.replace("_", " "),
        "carriers": _carrier_choices(),
        "email_value": values.get("email", user.email),
        "phone_value": values.get("phone", user.phone or ""),
        "carrier_value": values.get("carrier", user.carrier),
        "address_value": values.get(
            "address", values.get("street", address.street if address else "")
        ),
        "zip_value": values.get(
            "zip_code", values.get("zip", address.zip_code if address else "")
        ),
        "zip_plus4_value": values.get(
            "zip_plus4", address.zip_plus4 if address else ""
        ),
        "errors": errors or {},
    }


@never_cache
@role_required()
def account_settings_view(request: HttpRequest) -> HttpResponse:
    """Display the user's profile or a specific profile edit section."""
    edit = (request.GET.get("edit") or "").strip()
    if not edit:
        address = Address.objects.filter(user=request.user).first()
        return render(
            request,
            "all/profile.html",
            {
                "account": request.user,
                "address": address,
                "carrier_display": request.user.carrier.replace("_", " "),
            },
        )
    if edit not in {"account", "address", "password"}:
        return _render_message(
            request,
            title="Invalid section",
            message="Choose a profile section to edit.",
            status=HTTPStatus.BAD_REQUEST,
            back_url="/account_settings",
            back_label="My profile",
        )
    return render(
        request,
        "all/address.html",
        _profile_edit_context(request.user, edit),
    )


@never_cache
@role_required()
def update_account_view(request: HttpRequest) -> HttpResponse:
    """Verify current password and update account contact, address, or password."""
    if request.method != "POST":
        return redirect("/account_settings")

    section = (request.POST.get("section") or "").strip()
    try:
        update_own_profile(request.user, section, request.POST)
    except AccountValidationError as exc:
        if section not in {"account", "address", "password"}:
            return _render_message(
                request,
                title="Invalid section",
                message="Choose a profile section to edit.",
                status=exc.status,
                back_url="/account_settings",
                back_label="My profile",
            )
        return render(
            request,
            "all/address.html",
            _profile_edit_context(
                request.user, section, form_values=request.POST, errors=exc.errors
            ),
            status=exc.status,
        )

    if section == "password":
        django_logout(request)
        messages.success(request, "Password updated. Sign in with your new password.")
        return _no_store_redirect("/login_form.html")

    messages.success(request, "Account changes saved.")
    return _no_store_redirect("/account_settings")


# ---------------------------------------------------------------------------
# User account management & registration review (Admin / Poll Manager)
# ---------------------------------------------------------------------------


def _build_accounts_context(
    actor: Account,
    params: dict[str, Any],
    *,
    errors: dict[str, str] | None = None,
) -> tuple[dict[str, Any], int]:
    status_code = HTTPStatus.OK
    result = None
    try:
        result = list_accounts_for_management(actor, params)
    except AccountValidationError as exc:
        errors = {**(errors or {}), **exc.errors}
        status_code = exc.status

    query = {key: str(params.get(key) or "").strip() for key in _ACCOUNT_FILTERS}
    can_assign_precincts = actor.role == AccountRole.ADMINISTRATOR
    assignable = _assignable_roles(actor)
    precincts = precinct_choices() if can_assign_precincts else []

    rows: list[dict[str, Any]] = []
    if result is not None:
        return_to = urlencode({**query, "page": result.page})
        for acct in result.accounts:
            editable = acct.account_status in {
                AccountStatus.APPROVED,
                AccountStatus.SUSPENDED,
            } and _can_manage_target(actor, acct.role)
            pending = acct.account_status == AccountStatus.PENDING
            req = getattr(acct, "profile_request", None)
            addr = getattr(acct, "address", None)
            rows.append(
                {
                    "account": acct,
                    "editable": editable,
                    "pending": pending,
                    "status_pill": _status_pill_class(acct.account_status),
                    "can_edit_precinct": (
                        can_assign_precincts
                        and acct.role == AccountRole.POLL_MANAGER
                        and acct.account_status == AccountStatus.APPROVED
                    ),
                    "zip_code": addr.zip_code if addr is not None else None,
                    "submitted_at": req.submitted_at if pending and req else None,
                    "review_request_id": (
                        req.request_id
                        if pending and req and acct.role == AccountRole.VOTER
                        else None
                    ),
                    "manage_url": _build_url(
                        "/users/account",
                        {**query, "page": result.page, "user_id": acct.user_id},
                    ),
                    "return_to": return_to,
                }
            )

    prev_url = (
        _build_url("/users", {**query, "page": result.page - 1})
        if result is not None and result.page > 1
        else None
    )
    next_url = (
        _build_url("/users", {**query, "page": result.page + 1})
        if result is not None and result.page < result.pages
        else None
    )

    context = {
        "query": query,
        "result": result,
        "rows": rows,
        "roles": list(AccountRole.values),
        "assignable_roles": assignable,
        "statuses": list(AccountStatus.values),
        "editable_statuses": [AccountStatus.APPROVED, AccountStatus.SUSPENDED],
        "precincts": precincts,
        "can_assign_precincts": can_assign_precincts,
        "prev_url": prev_url,
        "next_url": next_url,
        "errors": errors or {},
    }
    return context, status_code


@never_cache
@role_required("Administrator", "Poll Manager")
def users_list_view(request: HttpRequest) -> HttpResponse:
    """List managed accounts with filters, pagination, and inline management forms."""
    context, status_code = _build_accounts_context(request.user, request.GET)
    return render(request, "admin/accounts.html", context, status=status_code)


@never_cache
@role_required("Administrator", "Poll Manager")
def create_user_view(request: HttpRequest) -> HttpResponse:
    """Create an Approved account with temporary password setup credentials."""
    assignable = _assignable_roles(request.user)
    if request.method != "POST":
        return render(
            request,
            "admin/account-create.html",
            {
                "roles": assignable,
                "carriers": _carrier_choices(),
                "form_data": {},
            },
        )

    try:
        result = create_managed_account(request.user, request.POST)
    except PermissionError as exc:
        return _render_message(
            request,
            title="Access Denied",
            message=str(exc),
            status=HTTPStatus.FORBIDDEN,
            back_url="/users",
            back_label="User accounts",
        )
    except AccountValidationError as exc:
        return render(
            request,
            "admin/account-create.html",
            {
                "roles": assignable,
                "carriers": _carrier_choices(),
                "form_data": request.POST,
                "errors": exc.errors,
            },
            status=exc.status,
        )

    return _render_message(
        request,
        title="Account created",
        notice_message=_NOTIFICATION_MESSAGES[result.notification_status],
        status=HTTPStatus.CREATED,
        back_url="/users",
        back_label="User accounts",
        resend_user_id=(
            result.user_id if result.notification_status == "failed" else None
        ),
    )


def _account_detail_context(
    actor: Account,
    target: Account,
    back_url: str,
    *,
    errors: dict[str, str] | None = None,
) -> dict[str, Any]:
    manageable = _can_manage_target(actor, target.role)
    editable = manageable and target.account_status in {
        AccountStatus.APPROVED,
        AccountStatus.SUSPENDED,
    }
    can_resend = (
        manageable
        and target.account_status == AccountStatus.APPROVED
        and target.must_change_password
    )
    can_assign_precincts = (
        actor.role == AccountRole.ADMINISTRATOR
        and target.role == AccountRole.POLL_MANAGER
        and target.account_status == AccountStatus.APPROVED
    )
    return {
        "target": target,
        "status_pill": _status_pill_class(target.account_status),
        "back_url": back_url,
        "manageable": manageable,
        "editable": editable,
        "assignable_roles": _assignable_roles(actor),
        "editable_statuses": [AccountStatus.APPROVED, AccountStatus.SUSPENDED],
        "can_resend": can_resend,
        "can_assign_precincts": can_assign_precincts,
        "precincts": precinct_choices() if can_assign_precincts else [],
        "errors": errors or {},
    }


def _detail_back_url(params: dict[str, Any]) -> str:
    kept = {
        key: str(params.get(key) or "").strip()
        for key in (*_ACCOUNT_FILTERS, "page")
        if str(params.get(key) or "").strip()
    }
    return _build_url("/users", kept)


@never_cache
@role_required("Administrator", "Poll Manager")
def account_detail_view(request: HttpRequest) -> HttpResponse:
    """Display one account's summary and role/status/resend/precinct actions."""
    back_url = _detail_back_url(request.GET)
    user_id = parse_positive_int(request.GET.get("user_id"))
    if user_id is None:
        return _render_message(
            request,
            title="Manage account",
            message="Invalid account ID. Return to the account list and select an account.",
            status=HTTPStatus.BAD_REQUEST,
            back_url=back_url,
            back_label="User accounts",
        )
    target = (
        Account.objects.select_related("precinct", "address", "profile_request")
        .filter(user_id=user_id)
        .first()
    )
    if target is None:
        return _render_message(
            request,
            title="Manage account",
            message="Account no longer available",
            status=HTTPStatus.NOT_FOUND,
            back_url=back_url,
            back_label="User accounts",
        )
    return render(
        request,
        "admin/account-detail.html",
        _account_detail_context(request.user, target, back_url),
    )


@never_cache
@role_required("Administrator", "Poll Manager")
def resend_credentials_view(request: HttpRequest) -> HttpResponse:
    """Reissue temporary setup credentials for an Approved account awaiting setup."""
    if request.method != "POST":
        return redirect("/users")

    target_id = parse_positive_int(request.POST.get("user_id"))
    if target_id is None:
        return _render_message(
            request,
            title="Credential resend",
            message="This account is not eligible for temporary-password resend.",
            status=HTTPStatus.BAD_REQUEST,
            back_url="/users",
            back_label="User accounts",
        )
    try:
        result = resend_temp_credentials(request.user, target_id)
    except PermissionError as exc:
        return _render_message(
            request,
            title="Access Denied",
            message=str(exc),
            status=HTTPStatus.FORBIDDEN,
            back_url="/users",
            back_label="User accounts",
        )
    except ValueError:
        return _render_message(
            request,
            title="Credential resend",
            message="This account is not eligible for temporary-password resend.",
            status=HTTPStatus.BAD_REQUEST,
            back_url="/users",
            back_label="User accounts",
        )

    return _render_message(
        request,
        title="Credential resend",
        notice_message=_NOTIFICATION_MESSAGES[result.notification_status],
        status=HTTPStatus.OK,
        back_url="/users",
        back_label="User accounts",
        resend_user_id=(
            result.user_id if result.notification_status == "failed" else None
        ),
    )


def _decode_return_to(raw: str) -> dict[str, str]:
    parsed = parse_qs(raw[:2000])
    return {
        key: values[0]
        for key, values in parsed.items()
        if values and key in {*_ACCOUNT_FILTERS, "page"}
    }


def _account_change_error_response(
    request: HttpRequest,
    *,
    target_id: int | None,
    return_to: str,
    field: str,
    message: str,
    status: int,
) -> HttpResponse:
    errors = {field: message}
    if return_to:
        query_params = _decode_return_to(return_to)
        context, _ = _build_accounts_context(
            request.user, query_params, errors=errors
        )
        return render(request, "admin/accounts.html", context, status=status)
    if target_id is not None:
        target = (
            Account.objects.select_related("precinct", "address", "profile_request")
            .filter(user_id=target_id)
            .first()
        )
        if target is not None:
            return render(
                request,
                "admin/account-detail.html",
                _account_detail_context(
                    request.user, target, "/users", errors=errors
                ),
                status=status,
            )
    return _render_message(
        request,
        title="Manage account",
        message=message,
        status=status,
        back_url="/users",
        back_label="User accounts",
    )


def _account_change_success_redirect(
    request: HttpRequest,
    *,
    target_id: int,
    return_to: str,
    notice: str,
) -> HttpResponse:
    messages.success(request, notice)
    if return_to:
        query_params = _decode_return_to(return_to)
        return _no_store_redirect(_build_url("/users", query_params))
    return _no_store_redirect(_build_url("/users/account", {"user_id": target_id}))


@never_cache
@role_required("Administrator", "Poll Manager")
def change_role_view(request: HttpRequest) -> HttpResponse:
    """Update a managed account's role via POST."""
    if request.method != "POST":
        return redirect("/users")

    target_id = parse_positive_int(request.POST.get("user_id"))
    new_role = request.POST.get("role_name") or request.POST.get("role") or ""
    return_to = (request.POST.get("return_to") or "").strip()
    try:
        if target_id is None:
            raise ValueError("Select an existing account.")
        changed = change_role(request.user, target_id, new_role)
    except PermissionError as exc:
        return _account_change_error_response(
            request,
            target_id=target_id,
            return_to=return_to,
            field="role_name",
            message=str(exc),
            status=HTTPStatus.FORBIDDEN,
        )
    except ValueError as exc:
        return _account_change_error_response(
            request,
            target_id=target_id,
            return_to=return_to,
            field="role_name",
            message=str(exc),
            status=HTTPStatus.BAD_REQUEST,
        )

    return _account_change_success_redirect(
        request,
        target_id=target_id,
        return_to=return_to,
        notice="Account change saved." if changed else "Nothing changed.",
    )


@never_cache
@role_required("Administrator", "Poll Manager")
def change_status_view(request: HttpRequest) -> HttpResponse:
    """Approve or suspend an Approved/Suspended account via POST."""
    if request.method != "POST":
        return redirect("/users")

    target_id = parse_positive_int(request.POST.get("user_id"))
    new_status = (
        request.POST.get("account_status") or request.POST.get("status") or ""
    )
    return_to = (request.POST.get("return_to") or "").strip()
    try:
        if target_id is None:
            raise ValueError("Select an existing account.")
        changed = change_status(request.user, target_id, new_status)
    except PermissionError as exc:
        return _account_change_error_response(
            request,
            target_id=target_id,
            return_to=return_to,
            field="account_status",
            message=str(exc),
            status=HTTPStatus.FORBIDDEN,
        )
    except ValueError as exc:
        return _account_change_error_response(
            request,
            target_id=target_id,
            return_to=return_to,
            field="account_status",
            message=str(exc),
            status=HTTPStatus.BAD_REQUEST,
        )

    return _account_change_success_redirect(
        request,
        target_id=target_id,
        return_to=return_to,
        notice="Account change saved." if changed else "Nothing changed.",
    )


@never_cache
@role_required("Administrator")
def change_precinct_view(request: HttpRequest) -> HttpResponse:
    """Assign or unassign a Poll Manager's managed precinct (Administrator only)."""
    if request.method != "POST":
        return redirect("/users")

    target_id = parse_positive_int(request.POST.get("user_id"))
    raw_precinct = (request.POST.get("precinct_id") or "").strip()
    return_to = (request.POST.get("return_to") or "").strip()
    try:
        if target_id is None:
            raise ValueError("Select an existing account.")
        if raw_precinct:
            precinct_id = parse_positive_int(raw_precinct)
            if precinct_id is None:
                raise ValueError("Select a precinct.")
            changed = assign_precinct_manager(
                precinct_id, target_id, actor_user_id=request.user.user_id
            )
            notice = (
                "Poll Manager assigned to the precinct."
                if changed
                else "Nothing changed."
            )
        else:
            target = Account.objects.filter(user_id=target_id).first()
            if target is None or target.role != AccountRole.POLL_MANAGER:
                raise PrecinctError(
                    {"manager_id": "Only accounts with the Poll Manager role can be assigned"}
                )
            if target.precinct_id is None:
                notice = "Nothing changed."
            else:
                unassign_precinct_manager(
                    target.precinct_id,
                    target_id,
                    actor_user_id=request.user.user_id,
                )
                notice = "Poll Manager removed from their precinct."
    except PermissionError as exc:
        return _account_change_error_response(
            request,
            target_id=target_id,
            return_to=return_to,
            field="precinct_id",
            message=str(exc),
            status=HTTPStatus.FORBIDDEN,
        )
    except PrecinctError as exc:
        msg = next(iter(exc.errors.values()), str(exc))
        return _account_change_error_response(
            request,
            target_id=target_id,
            return_to=return_to,
            field="precinct_id",
            message=msg,
            status=exc.status_code,
        )
    except ValueError as exc:
        return _account_change_error_response(
            request,
            target_id=target_id,
            return_to=return_to,
            field="precinct_id",
            message=str(exc),
            status=HTTPStatus.BAD_REQUEST,
        )

    if return_to:
        query_params = _decode_return_to(return_to)
        messages.success(request, notice)
        return _no_store_redirect(_build_url("/users", query_params))
    messages.success(request, notice)
    return _no_store_redirect("/users")


# ---------------------------------------------------------------------------
# Registration application review & evidence streaming
# ---------------------------------------------------------------------------


def _load_pending_voter_request(request_id: int | None) -> ProfileRequest | None:
    if request_id is None:
        raise ValueError("Select a valid request.")
    req = (
        ProfileRequest.objects.select_related("applicant", "applicant__address")
        .prefetch_related("evidences")
        .filter(request_id=request_id)
        .first()
    )
    if req is not None and (
        req.applicant.role != AccountRole.VOTER
        or req.request_status != RequestStatus.PENDING
        or req.applicant.account_status != AccountStatus.PENDING
    ):
        raise ValueError("Only Pending Voter applications can be reviewed.")
    return req


@never_cache
@role_required("Administrator", "Poll Manager")
def review_request_view(request: HttpRequest) -> HttpResponse:
    """Render applicant details, document previews/links, and Approve/Deny form."""
    request_id = parse_positive_int(request.GET.get("request_id"))
    try:
        profile_request = _load_pending_voter_request(request_id)
    except ValueError as exc:
        return render(
            request,
            "all/request-review.html",
            {"errors": {"review": str(exc)}, "decision_open": False},
            status=HTTPStatus.CONFLICT,
        )

    if profile_request is None:
        return render(
            request,
            "all/request-review.html",
            {"errors": {"review": "Application not found."}, "decision_open": False},
            status=HTTPStatus.NOT_FOUND,
        )

    evidences = list(profile_request.evidences.order_by("evidence_id"))
    documents: list[dict[str, Any]] = []
    usable = len(evidences) == 2
    for idx, evidence in enumerate(evidences, 1):
        available = True
        try:
            read_document(evidence.document_reference, evidence.document_type)
        except (OSError, ValueError):
            logger.exception(
                "Evidence read failed: request_id=%s evidence_id=%s",
                profile_request.request_id,
                evidence.evidence_id,
            )
            usable = False
            available = False
        documents.append(
            {
                "number": idx,
                "evidence_id": evidence.evidence_id,
                "document_type": evidence.document_type,
                "is_image": evidence.document_type.startswith("image/"),
                "available": available,
            }
        )

    applicant = profile_request.applicant
    address = getattr(applicant, "address", None)
    return render(
        request,
        "all/request-review.html",
        {
            "profile_request": profile_request,
            "applicant": applicant,
            "address": address,
            "documents": documents,
            "can_approve": usable,
            "decision_open": True,
        },
    )


@xframe_options_sameorigin
@role_required("Administrator", "Poll Manager")
def review_document_view(request: HttpRequest) -> HttpResponse:
    """Stream private identification document bytes with strict sandbox headers."""
    request_id = parse_positive_int(request.GET.get("request_id"))
    evidence_id = parse_positive_int(request.GET.get("evidence_id"))
    if request_id is None or evidence_id is None:
        return _render_message(
            request,
            title="Document not found",
            message="Document not found.",
            status=HTTPStatus.NOT_FOUND,
            back_url="/users?status=Pending",
            back_label="User accounts",
        )

    try:
        profile_request = _load_pending_voter_request(request_id)
    except ValueError:
        profile_request = None

    evidence: IdentificationEvidence | None = None
    if profile_request is not None:
        evidence = next(
            (
                item
                for item in profile_request.evidences.all()
                if item.evidence_id == evidence_id
            ),
            None,
        )
    if evidence is None:
        return _render_message(
            request,
            title="Document not found",
            message="Document not found.",
            status=HTTPStatus.NOT_FOUND,
            back_url="/users?status=Pending",
            back_label="User accounts",
        )

    try:
        content = read_document(evidence.document_reference, evidence.document_type)
        content_type = _DOCUMENT_CONTENT_TYPES[evidence.document_type]
    except (OSError, ValueError, KeyError):
        logger.exception(
            "Document read failed: request_id=%s evidence_id=%s",
            request_id,
            evidence_id,
        )
        return _render_message(
            request,
            title="Document unavailable",
            message="Document is missing or unreadable.",
            status=HTTPStatus.NOT_FOUND,
            back_url=f"/requests/review?request_id={request_id}",
            back_label="Back to review",
        )

    response = HttpResponse(content, content_type=content_type)
    response["Content-Disposition"] = "inline"
    response["Cache-Control"] = "no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "sandbox"
    return response


@never_cache
@role_required("Administrator", "Poll Manager")
def decide_request_view(request: HttpRequest) -> HttpResponse:
    """Approve or deny a Pending Voter registration application."""
    if request.method != "POST":
        return redirect("/users?status=Pending")

    decision = (request.POST.get("decision") or "").strip()
    if decision not in {"Approve", "Deny"}:
        return render(
            request,
            "all/request-review.html",
            {"errors": {"decision": "Select Approve or Deny."}, "decision_open": False},
            status=HTTPStatus.BAD_REQUEST,
        )

    request_id = parse_positive_int(request.POST.get("request_id"))
    if request_id is None:
        return render(
            request,
            "all/request-review.html",
            {"errors": {"request_id": "Select a valid request."}, "decision_open": False},
            status=HTTPStatus.BAD_REQUEST,
        )

    notes = request.POST.get("notes") or ""
    try:
        decide_profile_request(request.user, request_id, decision, notes)
    except PermissionError:
        return render(
            request,
            "all/request-review.html",
            {
                "errors": {"review": "Access denied for this application."},
                "decision_open": False,
            },
            status=HTTPStatus.FORBIDDEN,
        )
    except (ReviewConflict, ValueError) as exc:
        return render(
            request,
            "all/request-review.html",
            {"errors": {"review": str(exc)}, "decision_open": False},
            status=HTTPStatus.CONFLICT,
        )

    return render(
        request,
        "all/request-review.html",
        {
            "notice_message": (
                f"Application {'approved' if decision == 'Approve' else 'denied'}."
            ),
            "decision_open": False,
        },
    )


# ---------------------------------------------------------------------------
# Voter directory & role-differentiated voter profile
# ---------------------------------------------------------------------------


def _voter_geography_options() -> dict[str, list[tuple[int, str]]]:
    return {
        "states": [
            (s.state_id, f"{s.state_name} ({s.state_code})")
            for s in State.objects.all()
        ],
        "counties": [
            (c.county_id, f"{c.county_name} ({c.state.state_code})")
            for c in County.objects.select_related("state").all()
        ],
        "cities": [
            (
                c.city_id,
                f"{c.city_name} ({c.county.county_name}, {c.county.state.state_code})",
            )
            for c in City.objects.select_related("county__state").all()
        ],
        "precincts": precinct_choices(),
    }


@never_cache
@role_required("Administrator", "Poll Manager")
def voter_directory_view(request: HttpRequest) -> HttpResponse:
    """Search Voters with filters, sortable columns, filter chips, and pagination."""
    values = {
        key: str(request.GET.get(key) or "").strip() for key in _VOTER_QUERY_KEYS
    }
    errors: dict[str, str] = {}
    result = None
    status_code = HTTPStatus.OK
    try:
        result = search_voters(request.user, request.GET)
    except AccountValidationError as exc:
        errors = exc.errors
        status_code = exc.status

    current_sort = result.sort if result is not None else (values["sort"] or "name")
    current_dir = result.direction if result is not None else (values["dir"] or "asc")
    current_page = result.page if result is not None else 1

    base_params = {k: v for k, v in values.items() if v}
    column_headers = []
    for key, label in _VOTER_COLUMNS:
        next_dir = (
            "desc" if current_sort == key and current_dir == "asc" else "asc"
        )
        aria_sort = (
            ("ascending" if current_dir == "asc" else "descending")
            if current_sort == key
            else "none"
        )
        column_headers.append(
            {
                "key": key,
                "label": label,
                "aria_sort": aria_sort,
                "url": _build_url(
                    "/voters",
                    {**base_params, "sort": key, "dir": next_dir, "page": 1},
                ),
            }
        )

    voter_rows = []
    if result is not None:
        for item in result.voters:
            voter_rows.append(
                {
                    "voter_id": item.voter_id,
                    "name": item.name,
                    "zip": item.zip or "Unassigned",
                    "precinct": item.precinct or "Unassigned",
                    "status": item.status,
                    "status_pill": _status_pill_class(item.status),
                    "profile_url": _build_url(
                        "/voters/profile",
                        {
                            **base_params,
                            "sort": current_sort,
                            "dir": current_dir,
                            "page": current_page,
                            "user_id": item.voter_id,
                        },
                    ),
                }
            )

    filter_chips = []
    for key in _VOTER_FILTERS:
        val = values.get(key, "")
        if val:
            chip_params = {**base_params, "page": 1}
            chip_params.pop(key, None)
            filter_chips.append(
                {
                    "label": f"Remove {_VOTER_FILTER_LABELS.get(key, key)}: {val} ×",
                    "url": _build_url("/voters", chip_params),
                }
            )

    prev_url = (
        _build_url(
            "/voters",
            {**base_params, "sort": current_sort, "dir": current_dir, "page": result.page - 1},
        )
        if result is not None and result.page > 1
        else None
    )
    next_url = (
        _build_url(
            "/voters",
            {**base_params, "sort": current_sort, "dir": current_dir, "page": result.page + 1},
        )
        if result is not None and result.page < result.pages
        else None
    )

    return render(
        request,
        "all/directory.html",
        {
            "values": values,
            "sort": current_sort,
            "direction": current_dir,
            "result": result,
            "voter_rows": voter_rows,
            "column_headers": column_headers,
            "filter_chips": filter_chips,
            "prev_url": prev_url,
            "next_url": next_url,
            "statuses": list(AccountStatus.values),
            **_voter_geography_options(),
            "errors": errors,
        },
        status=status_code,
    )


@never_cache
@role_required("Administrator", "Poll Manager")
def voter_profile_view(request: HttpRequest) -> HttpResponse:
    """Display role-differentiated voter details; never loads ID evidence."""
    back_params = {
        key: str(request.GET.get(key) or "").strip()
        for key in _VOTER_QUERY_KEYS
        if str(request.GET.get(key) or "").strip()
    }
    back_url = _build_url("/voters", back_params)
    user_id = parse_positive_int(request.GET.get("user_id"))
    if user_id is None:
        return render(
            request,
            "all/resident.html",
            {
                "back_url": back_url,
                "errors": {
                    "user_id": (
                        "Invalid voter ID. Return to the search results and select a voter."
                    )
                },
            },
            status=HTTPStatus.BAD_REQUEST,
        )

    profile = get_voter_profile(request.user, user_id)
    if profile is None:
        return render(
            request,
            "all/resident.html",
            {
                "back_url": back_url,
                "errors": {"user_id": "Voter not found. They may have been removed."},
            },
            status=HTTPStatus.NOT_FOUND,
        )

    return render(
        request,
        "all/resident.html",
        {
            "back_url": back_url,
            "profile": profile,
            "fields": profile["fields"],
            "is_limited": request.user.role != AccountRole.ADMINISTRATOR,
        },
    )
