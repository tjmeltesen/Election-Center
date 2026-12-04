"""UC01 controllers: Administrators manage precincts and voter coverage.

Every POST validates a CSRF token bound to the session, resolves the
Administrator from the session cookie, and redirects after success. Model
methods recheck the role under a row lock (UC01-FR01, UC01-NFR01).
"""

from __future__ import annotations

from collections.abc import Callable
from http import HTTPStatus

from sqlalchemy.exc import SQLAlchemyError

from controllers.base.response import Response
from controllers.base.view_helpers import message_response
from controllers.precinct_views import (
    CSRF_SCOPE,
    list_page,
    manage_page,
    manage_url,
    new_page,
)
from models.precincts import (
    PrecinctConstituency,
    PrecinctError,
    PrecinctProfile,
    ZipCoverage,
    assign_manager,
    parse_zip_range,
    unassign_manager,
)
from models.precincts.profile import PROFILE_FIELDS
from services.internal import precinctService
from services.logger import get_logger
from services.security.hashing import generate_csrf_token, validate_csrf_token

logger = get_logger(__name__)

SAVE_FAILED = {
    "save": "The change could not be saved and nothing was modified. Try again."
}


def _positive(value: object) -> int | None:
    text = str(value or "").strip()
    if not (text.isascii() and text.isdecimal()) or not 0 < int(text) <= 2_147_483_647:
        return None
    return int(text)


def _denied() -> Response:
    return message_response("Access denied for your role.", HTTPStatus.FORBIDDEN)


def _strings(submission: dict[str, object]) -> dict[str, str]:
    return {key: value for key, value in submission.items() if isinstance(value, str)}


def precinct_list(notice: str = "", session_token: str | None = None) -> Response:
    try:
        precinctService.administrator(session_token)
    except PermissionError:
        return _denied()
    return list_page(
        precinctService.list_precincts(), precinctService.unassigned_voters(), notice
    )


def precinct_new_form(session_token: str | None = None) -> Response:
    try:
        precinctService.administrator(session_token)
    except PermissionError:
        return _denied()
    return new_page(
        generate_csrf_token(session_token, CSRF_SCOPE),
        precinctService.choices_for_new(),
    )


def precinct_create(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    if not validate_csrf_token(session_token, CSRF_SCOPE, csrf_token):
        return message_response(
            "Invalid or expired form. Reload and try again.", HTTPStatus.FORBIDDEN
        )
    try:
        actor = precinctService.administrator(session_token)
    except PermissionError:
        return _denied()
    values = _strings(submission)
    profile = {name: values.get(name, "") for name in PROFILE_FIELDS}
    try:
        precinct = precinctService.create_precinct(
            actor,
            _positive(values.get("city_id")),
            values.get("precinct_name", ""),
            dict(profile),
        )
    except (PrecinctError, SQLAlchemyError, PermissionError) as error:
        if isinstance(error, PermissionError):
            return _denied()
        if isinstance(error, SQLAlchemyError):
            logger.error("Precinct creation failed error_type=%s", type(error).__name__)
        errors = error.errors if isinstance(error, PrecinctError) else SAVE_FAILED
        status = (
            error.status
            if isinstance(error, PrecinctError)
            else HTTPStatus.SERVICE_UNAVAILABLE
        )
        return new_page(
            generate_csrf_token(session_token, CSRF_SCOPE),
            precinctService.choices_for_new(),
            values,
            errors,
            status,
        )
    return Response(
        status=HTTPStatus.SEE_OTHER,
        location=manage_url(precinct.precinct_id, "created"),
        headers={"Cache-Control": "no-store"},
    )


def precinct_manage(
    precinct_id: str = "", notice: str = "", session_token: str | None = None
) -> Response:
    try:
        precinctService.administrator(session_token)
    except PermissionError:
        return _denied()
    identifier = _positive(precinct_id)
    detail = precinctService.precinct_detail(identifier) if identifier else None
    if detail is None:
        return message_response("Precinct not found.", HTTPStatus.NOT_FOUND)
    return manage_page(
        detail, generate_csrf_token(session_token, CSRF_SCOPE), notice=notice
    )


def _mutation(
    session_token: str | None,
    csrf_token: str,
    submission: dict[str, object],
    action: Callable[[int, int, dict[str, str]], str],
    *,
    keep_profile_values: bool = False,
) -> Response:
    """Shared POST flow: CSRF, actor, precinct, action, then redirect or errors."""
    if not validate_csrf_token(session_token, CSRF_SCOPE, csrf_token):
        return message_response(
            "Invalid or expired form. Reload and try again.", HTTPStatus.FORBIDDEN
        )
    try:
        actor = precinctService.administrator(session_token)
    except PermissionError:
        return _denied()
    values = _strings(submission)
    precinct_id = _positive(values.get("precinct_id"))
    if precinct_id is None:
        return message_response("Precinct not found.", HTTPStatus.NOT_FOUND)
    try:
        notice = action(actor, precinct_id, values)
    except PermissionError:
        return _denied()
    except (PrecinctError, SQLAlchemyError) as error:
        if isinstance(error, SQLAlchemyError):
            logger.error("Precinct change failed error_type=%s", type(error).__name__)
            errors, status = SAVE_FAILED, HTTPStatus.SERVICE_UNAVAILABLE
        else:
            errors, status = error.errors, error.status
        detail = precinctService.precinct_detail(precinct_id)
        if detail is None:
            return message_response("Precinct not found.", HTTPStatus.NOT_FOUND)
        return manage_page(
            detail,
            generate_csrf_token(session_token, CSRF_SCOPE),
            values=(
                values
                if keep_profile_values
                else {k: v for k, v in values.items() if k not in PROFILE_FIELDS}
            ),
            errors=errors,
            status=status,
        )
    return Response(
        status=HTTPStatus.SEE_OTHER,
        location=manage_url(precinct_id, notice),
        headers={"Cache-Control": "no-store"},
    )


def precinct_profile_submit(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    def save(actor: int, precinct_id: int, values: dict[str, str]) -> str:
        changed = PrecinctProfile.save(
            precinct_id,
            actor_user_id=actor,
            **{name: values.get(name, "") for name in PROFILE_FIELDS},
        )
        return "profile" if changed else "unchanged"

    return _mutation(
        session_token, csrf_token, submission, save, keep_profile_values=True
    )


def precinct_coverage_add(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    def add(actor: int, precinct_id: int, values: dict[str, str]) -> str:
        zip_range = parse_zip_range(
            values.get("zip_start", ""), values.get("zip_end", "")
        )
        added = ZipCoverage.add(precinct_id, zip_range, actor_user_id=actor)
        return "coverage_added" if added else "unchanged"

    return _mutation(session_token, csrf_token, submission, add)


def precinct_coverage_remove(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    def remove(actor: int, precinct_id: int, values: dict[str, str]) -> str:
        zip_range = parse_zip_range(
            values.get("zip_start", ""), values.get("zip_end", "")
        )
        ZipCoverage.remove(precinct_id, zip_range, actor_user_id=actor)
        return "coverage_removed"

    return _mutation(session_token, csrf_token, submission, remove)


def precinct_constituency_link(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    def link(actor: int, precinct_id: int, values: dict[str, str]) -> str:
        constituency_id = _positive(values.get("constituency_id"))
        if constituency_id is None:
            raise PrecinctError({"constituency_id": "Select a constituency"})
        changed = PrecinctConstituency.link(
            precinct_id,
            actor_user_id=actor,
            elected_body=values.get("elected_body", ""),
            constituency_id=constituency_id,
        )
        return "linked" if changed else "unchanged"

    return _mutation(session_token, csrf_token, submission, link)


def precinct_constituency_unlink(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    def unlink(actor: int, precinct_id: int, values: dict[str, str]) -> str:
        PrecinctConstituency.unlink(
            precinct_id, values.get("elected_body", ""), actor_user_id=actor
        )
        return "unlinked"

    return _mutation(session_token, csrf_token, submission, unlink)


def precinct_manager_assign(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    def assign(actor: int, precinct_id: int, values: dict[str, str]) -> str:
        manager_id = _positive(values.get("manager_id"))
        if manager_id is None:
            raise PrecinctError({"manager_id": "Select a Poll Manager"})
        changed = assign_manager(precinct_id, manager_id, actor_user_id=actor)
        return "assigned" if changed else "unchanged"

    return _mutation(session_token, csrf_token, submission, assign)


def precinct_manager_unassign(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    def unassign(actor: int, precinct_id: int, values: dict[str, str]) -> str:
        manager_id = _positive(values.get("manager_id"))
        if manager_id is None:
            raise PrecinctError({"manager_id": "Select a Poll Manager"})
        unassign_manager(precinct_id, manager_id, actor_user_id=actor)
        return "unassigned"

    return _mutation(session_token, csrf_token, submission, unassign)
