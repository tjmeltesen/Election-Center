"""Select a complete HTML view and supply its JSON data for browser binding."""

import json
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from controllers.base.response import Response
from services.security import session as session_service

VIEWS_PAGES = Path(__file__).resolve().parents[2] / "views"

PAGE_VIEWS = {
    "landing": "index.html",
    "sign-in": "all/sign-in.html",
    "register": "all/register.html",
    "help": "all/help.html",
    "voting-guide": "all/voting-guide.html",
    "election-results": "all/results.html",
    "RecoveryRequestView": "all/recover.html",
    "CodeConfirmationView": "all/recover-verify.html",
    "NewPasswordView": "all/recover-reset.html",
    "PasswordSetupView": "all/recover-reset.html",
    "AccountListView": "admin/accounts.html",
    "AccountDetailView": "admin/account-detail.html",
    "AccountProfileView": "all/profile.html",
    "AccountCreationView": "admin/account-create.html",
    "AccountUpdateView": "all/address.html",
    "AccountCreationResultView": "all/message.html",
    "request-review": "all/request-review.html",
    "VoterSearchView": "all/directory.html",
    "VoterProfileView": "all/resident.html",
    "ElectionFormView": "admin/election-edit.html",
    "RaceFormView": "admin/race-edit.html",
    "CandidateFormView": "admin/candidate-edit.html",
    "GeographyView": "admin/geography.html",
    "GeographyFormView": "admin/geography-edit.html",
    "ElectionDeleteView": "all/confirm.html",
    "ElectionReleaseView": "all/confirm.html",
    "GeographyDeleteView": "all/confirm.html",
    "ElectionResultView": "all/message.html",
    "GeographyResultView": "all/message.html",
    "message": "all/message.html",
    "precinct-list": "admin/precincts.html",
    "precinct-new": "admin/precinct-edit.html",
    "precinct-manage": "admin/precinct-detail.html",
    "vote-list": "voter/vote.html",
    "vote-ballot": "voter/vote-race.html",
    "vote-review": "voter/vote-review.html",
    "vote-done": "voter/vote-receipt.html",
    "vote-problem": "all/message.html",
}


def page_document(payload: dict[str, Any], request_path: str = "/") -> bytes:
    """Render the selected document without assembling HTML partials."""
    screen, data = payload["screen"], payload.get("data", {})
    if screen == "home":
        folder = {"Administrator": "admin", "Poll Manager": "manager"}.get(
            data.get("role"), "voter"
        )
        filename = f"{folder}/home.html"
    elif screen == "ElectionDashboardView":
        filename = {
            "elections": "admin/elections.html",
            "races": "admin/election-detail.html",
            "candidates": "admin/race-detail.html",
        }.get(data.get("tab"), "admin/elections.html")
    elif screen == "ballots":
        route = urlsplit(request_path)
        pair = parse_qs(route.query).get("election_id")
        filename = (
            "all/ballot-detail.html"
            if route.path == "/ballots/preview" or pair
            else "all/ballots.html"
        )
    else:
        filename = PAGE_VIEWS.get(screen, "all/message.html")
    # JSON cannot terminate its script element, even with hostile field values.
    initial_data = json.dumps(payload).replace("<", "\\u003c").replace("&", "\\u0026")
    document = (VIEWS_PAGES / filename).read_text(encoding="utf-8")
    return document.replace("<!--PAGE_DATA-->", initial_data).encode("utf-8")


def page_response(
    screen: str,
    data: dict[str, Any] | None = None,
    *,
    status: HTTPStatus = HTTPStatus.OK,
) -> Response:
    return Response(
        status=status,
        body=json.dumps({"screen": screen, "data": data or {}}).encode("utf-8"),
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
        },
    )


def root_controller(session_token: str | None = None) -> Response:
    if session_token and session_service.get_session(session_token):
        return Response(
            status=HTTPStatus.FOUND,
            location="/home",
            headers={"Cache-Control": "no-store"},
        )
    return page_response("landing")


def help_controller() -> Response:
    return page_response("help")


def voting_guide_controller() -> Response:
    return page_response("voting-guide")


def not_found_controller() -> Response:
    return page_response(
        "message",
        {"title": "404 Not Found", "message": "This page could not be found."},
        status=HTTPStatus.NOT_FOUND,
    )
