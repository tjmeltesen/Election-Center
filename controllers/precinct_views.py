"""Precinct display state; the browser builds tables and forms."""

from http import HTTPStatus
from urllib.parse import urlencode
from collections.abc import Mapping
from controllers.base.rendering import page_response
from controllers.base.presentation import public_data
from controllers.base.response import Response
from services.internal.precinctService import PrecinctRow, PrecinctDetail

CSRF_SCOPE = "/precincts"
NOTICES = {
    "created": "Precinct created.",
    "profile": "Polling location and office contact saved.",
    "unchanged": "No changes were needed.",
    "coverage_added": "ZIP+4 coverage added and voters reassigned.",
    "coverage_removed": "ZIP+4 coverage removed; affected voters are now unassigned.",
    "linked": "Constituency link saved.",
    "unlinked": "Constituency link removed.",
    "assigned": "Poll Manager assigned.",
    "unassigned": "Poll Manager removed from this precinct.",
}


def manage_url(precinct_id: int, notice: str = "") -> str:
    query: dict[str, str | int] = {"precinct_id": precinct_id}
    if notice:
        query["notice"] = notice
    return "/precincts/manage?" + urlencode(query)


def list_page(rows: list[PrecinctRow], unassigned: int, notice: str = "") -> Response:
    return page_response(
        "precinct-list",
        {
            "role": "Administrator",
            "rows": public_data(rows),
            "unassigned": unassigned,
            "message": NOTICES.get(notice, ""),
        },
    )


def new_page(
    csrf_token: str,
    cities: list[tuple[int, str]],
    values: Mapping[str, str] | None = None,
    errors: Mapping[str, str] | None = None,
    status: HTTPStatus = HTTPStatus.OK,
) -> Response:
    return page_response(
        "precinct-new",
        {
            "role": "Administrator",
            "csrf_token": csrf_token,
            "cities": cities,
            "values": values or {},
            "errors": errors or {},
        },
        status=status,
    )


def manage_page(
    detail: PrecinctDetail,
    csrf_token: str,
    *,
    notice: str = "",
    values: Mapping[str, str] | None = None,
    errors: Mapping[str, str] | None = None,
    status: HTTPStatus = HTTPStatus.OK,
) -> Response:
    return page_response(
        "precinct-manage",
        {
            "role": "Administrator",
            "detail": public_data(detail),
            "csrf_token": csrf_token,
            "message": NOTICES.get(notice, ""),
            "values": values,
            "errors": errors or {},
        },
        status=status,
    )
