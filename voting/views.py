"""Django views for voter ballots, declared election results, and precinct declarations."""

from __future__ import annotations

from collections.abc import Mapping
from http import HTTPStatus
from typing import Any
from urllib.parse import urlencode

from django.core.exceptions import ObjectDoesNotExist
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST

from common.auth import role_required
from common.timezones import format_central
from voting.services import (
    ABSTAIN,
    RACE_PREFIX,
    STATUS_AWAITING,
    ResultsError,
    VotingError,
    cast_vote,
    declare_precinct_results,
    get_declaration_detail,
    get_declared_election_results,
    list_declarable_precincts,
    list_declared_elections,
    list_voter_elections,
    open_ballot,
    review_ballot,
)


def _no_store(response: HttpResponse) -> HttpResponse:
    response["Cache-Control"] = "no-store"
    return response


def _format_voter_elections(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    formatted: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["start_date_display"] = format_central(row["start_date"])
        item["end_date_display"] = format_central(row["end_date"])
        item["activation_start_display"] = format_central(row["activation_start"])
        item["activation_end_display"] = format_central(row["activation_end"])
        item["is_activated"] = (
            row["activation_start"] is not None and row["activation_end"] is not None
        )
        formatted.append(item)
    return formatted


def _precinct_contacts(
    elections: list[dict[str, Any]], user: Any
) -> list[dict[str, Any]]:
    contacts: list[dict[str, Any]] = []
    seen_precincts: set[int] = set()
    for row in elections:
        pid = row["precinct_id"]
        if pid in seen_precincts:
            continue
        seen_precincts.add(pid)
        contacts.append(
            {
                "precinct_name": row["precinct_name"],
                "polling_location": row.get("polling_location"),
                "office_name": row.get("office_name"),
                "office_phone": row.get("office_phone"),
                "office_email": row.get("office_email"),
                "office_mailing_address": row.get("office_mailing_address"),
            }
        )
    if not contacts and getattr(user, "precinct", None) is not None:
        precinct = user.precinct
        try:
            profile = precinct.profile
        except ObjectDoesNotExist:
            profile = None
        contacts.append(
            {
                "precinct_name": precinct.precinct_name,
                "polling_location": profile.polling_location if profile else None,
                "office_name": profile.office_name if profile else None,
                "office_phone": profile.office_phone if profile else None,
                "office_email": profile.office_email if profile else None,
                "office_mailing_address": (
                    profile.office_mailing_address if profile else None
                ),
            }
        )
    return contacts


def _render_vote_list(
    request: HttpRequest,
    *,
    errors: dict[str, str] | None = None,
    status: int = HTTPStatus.OK,
) -> HttpResponse:
    elections: list[dict[str, Any]] = []
    try:
        elections = _format_voter_elections(list_voter_elections(request.user))
    except VotingError as err:
        if errors is None:
            errors = {"ballot": err.message}
            status = err.status_code
    return _no_store(
        render(
            request,
            "voter/vote.html",
            {
                "elections": elections,
                "precinct_contacts": _precinct_contacts(elections, request.user),
                "errors": errors or {},
            },
            status=status,
        )
    )


def _apply_ballot_selections(
    ballot: dict[str, Any],
    selections: Mapping[int, int | None] | None = None,
    raw_post: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    races_out: list[dict[str, Any]] = []
    for race in ballot["races"]:
        race_id = race["race_id"]
        selected_val: str | None = None
        if selections is not None and race_id in selections:
            cand_id = selections[race_id]
            selected_val = ABSTAIN if cand_id is None else str(cand_id)
        elif raw_post is not None:
            raw_val = raw_post.get(f"{RACE_PREFIX}{race_id}")
            if isinstance(raw_val, str):
                selected_val = raw_val

        candidates_out = [
            {
                **cand,
                "selected": selected_val == str(cand["candidate_id"]),
            }
            for cand in race["candidates"]
        ]
        races_out.append(
            {
                **race,
                "candidates": candidates_out,
                "abstain_selected": selected_val == ABSTAIN,
            }
        )
    return {**ballot, "races": races_out}


@role_required("Voter")
@require_GET
def vote_home(request: HttpRequest) -> HttpResponse:
    """List eligible elections, polling location, and ballot activation status."""
    return _render_vote_list(request)


@role_required("Voter")
@require_GET
def vote_ballot(request: HttpRequest) -> HttpResponse:
    """Display ordered races and candidate/abstain choices for an open ballot."""
    election_id = request.GET.get("election_id", "")
    try:
        ballot = open_ballot(request.user, election_id)
    except VotingError as err:
        return _render_vote_list(
            request, errors={"ballot": err.message}, status=err.status_code
        )
    return _no_store(
        render(
            request,
            "voter/vote-race.html",
            {"ballot": _apply_ballot_selections(ballot)},
        )
    )


@role_required("Voter")
@require_POST
def vote_review(request: HttpRequest) -> HttpResponse:
    """Validate selections and render the review page or return to ballot editing."""
    election_id = request.POST.get("election_id", "")
    try:
        review = review_ballot(request.user, election_id, request.POST)
    except VotingError as err:
        if err.status_code == HTTPStatus.BAD_REQUEST:
            try:
                ballot = open_ballot(request.user, election_id)
            except VotingError as open_err:
                return _render_vote_list(
                    request,
                    errors={"ballot": open_err.message},
                    status=open_err.status_code,
                )
            return _no_store(
                render(
                    request,
                    "voter/vote-race.html",
                    {
                        "ballot": _apply_ballot_selections(
                            ballot, raw_post=request.POST
                        ),
                        "errors": {"ballot": err.message},
                    },
                    status=err.status_code,
                )
            )
        return _render_vote_list(
            request, errors={"ballot": err.message}, status=err.status_code
        )

    if request.POST.get("change_choices") == "1":
        ballot = open_ballot(request.user, election_id)
        return _no_store(
            render(
                request,
                "voter/vote-race.html",
                {"ballot": _apply_ballot_selections(ballot, review["selections"])},
            )
        )

    return _no_store(
        render(request, "voter/vote-review.html", {"review": review})
    )


@role_required("Voter")
@require_POST
def vote_cast(request: HttpRequest) -> HttpResponse:
    """Atomically cast the voter's ballot and redirect to the confirmation receipt."""
    election_id = request.POST.get("election_id", "")
    try:
        cast_vote(request.user, election_id, request.POST)
    except VotingError as err:
        return _render_vote_list(
            request, errors={"ballot": err.message}, status=err.status_code
        )
    response = redirect("/vote/done")
    response.status_code = HTTPStatus.SEE_OTHER
    return _no_store(response)


@role_required("Voter")
@require_GET
def vote_done(request: HttpRequest) -> HttpResponse:
    """Render a generic print-friendly receipt without storing or showing choices."""
    return _no_store(render(request, "voter/vote-receipt.html"))


@role_required("Administrator", "Poll Manager", "Voter")
@require_GET
def results(request: HttpRequest) -> HttpResponse:
    """List declared ended elections or show candidate vote counts for one election."""
    election_id = request.GET.get("election_id", "").strip()
    if not election_id:
        elections = [
            {**item, "end_date_display": format_central(item["end_date"])}
            for item in list_declared_elections()
        ]
        return render(request, "all/results.html", {"elections": elections})

    try:
        result = get_declared_election_results(election_id)
    except ResultsError as err:
        elections = [
            {**item, "end_date_display": format_central(item["end_date"])}
            for item in list_declared_elections()
        ]
        return render(
            request,
            "all/results.html",
            {"elections": elections, "errors": {"election": err.message}},
            status=err.status_code,
        )

    races_out: list[dict[str, Any]] = []
    for race in result["races"]:
        total_votes = sum(c["vote_count"] for c in race["candidates"])
        candidates_out = [
            {
                **cand,
                "share_display": (
                    f"{(cand['vote_count'] / total_votes) * 100:.1f}%"
                    if total_votes
                    else "—"
                ),
            }
            for cand in race["candidates"]
        ]
        races_out.append({**race, "candidates": candidates_out})

    return render(
        request,
        "all/results.html",
        {
            "result": {
                **result,
                "end_date_display": format_central(result["end_date"]),
                "races": races_out,
            }
        },
    )


def _declaration_notice(
    notice: str, remaining: int | None, role: str
) -> str | None:
    if notice == "published":
        return (
            "Precinct results declared. Every precinct has now declared, "
            "so the election results are published."
        )
    if notice == "declared":
        message = "Precinct results declared."
        if remaining:
            pending = (
                "1 precinct still needs"
                if remaining == 1
                else f"{remaining} precincts still need"
            )
            message += f" {pending} to declare before election results are published."
            if role == "Poll Manager":
                message += " An administrator can declare outstanding precincts."
        return message
    return None


def _format_declaration_detail(detail: dict[str, Any]) -> dict[str, Any]:
    return {
        **detail,
        "end_date_display": format_central(detail["end_date"]),
        "declared_at_display": format_central(detail["declared_at"]),
        "can_declare": detail["status"] == STATUS_AWAITING,
    }


@role_required("Administrator", "Poll Manager")
def declare_results(request: HttpRequest) -> HttpResponse:
    """List declarable precincts or show/submit a precinct declaration."""
    if request.method == "POST":
        election_id = request.POST.get("election_id", "")
        precinct_id = request.POST.get("precinct_id", "")
        if request.POST.get("confirmed") != "yes":
            error_msg = "Confirm the counts before declaring this precinct."
            try:
                detail = _format_declaration_detail(
                    get_declaration_detail(request.user, election_id, precinct_id)
                )
                return render(
                    request,
                    "manager/declare.html",
                    {"detail": detail, "errors": {"declaration": error_msg}},
                    status=HTTPStatus.BAD_REQUEST,
                )
            except ResultsError as err:
                return render(
                    request,
                    "manager/declare.html",
                    {"errors": {"declaration": err.message}},
                    status=err.status_code,
                )

        try:
            outcome = declare_precinct_results(request.user, election_id, precinct_id)
        except ResultsError as err:
            return render(
                request,
                "manager/declare.html",
                {"errors": {"declaration": err.message}},
                status=err.status_code,
            )

        query = urlencode(
            {
                "election_id": outcome["election_id"],
                "precinct_id": outcome["precinct_id"],
                "notice": "published" if outcome["published"] else "declared",
            }
        )
        response = redirect(f"/results/declare?{query}")
        response.status_code = HTTPStatus.SEE_OTHER
        return _no_store(response)

    if request.method != "GET":
        return HttpResponse(status=HTTPStatus.METHOD_NOT_ALLOWED)

    election_id = request.GET.get("election_id", "").strip()
    precinct_id = request.GET.get("precinct_id", "").strip()
    notice = request.GET.get("notice", "").strip()

    if not election_id and not precinct_id:
        precincts = [
            {**row, "end_date_display": format_central(row["end_date"])}
            for row in list_declarable_precincts(request.user)
        ]
        return render(
            request,
            "manager/declare.html",
            {
                "precincts": precincts,
                "notice_message": _declaration_notice(
                    notice, None, request.user.role
                ),
            },
        )

    try:
        detail = _format_declaration_detail(
            get_declaration_detail(request.user, election_id, precinct_id)
        )
    except ResultsError as err:
        return render(
            request,
            "manager/declare.html",
            {"errors": {"declaration": err.message}},
            status=err.status_code,
        )

    return render(
        request,
        "manager/declare.html",
        {
            "detail": detail,
            "notice_message": _declaration_notice(
                notice, detail.get("remaining_precincts"), request.user.role
            ),
        },
    )
