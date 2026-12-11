"""Django views for election setup, deletion, result release, and precinct ballots."""

from __future__ import annotations

from datetime import date, datetime
from http import HTTPStatus
import json
from typing import Any

from django.contrib import messages
from django.db.models import Count, Prefetch
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from auditing.models import AuditAction, AuditEvent
from common.auth import role_required
from common.timezones import CENTRAL_TIME_ZONE, format_central, utc_to_central
from common.validators import parse_positive_int
from elections.models import (
    ELECTION_STATUSES,
    Ballot,
    Candidate,
    Election,
    ElectionEligibility,
    ElectionPrecinct,
    ElectionStatus,
    ManagerAssignment,
    Race,
    RaceApplicability,
)
from elections.services import (
    BallotError,
    ElectionError,
    activate_ballot,
    ballot_races_for_pair,
    create_election_setup,
    deactivate_ballot,
    delete_blocker,
    delete_record,
    election_as_central_dict,
    generate_ballot,
    list_elections,
    refresh_election_statuses,
    release_blocker,
    release_race_results,
    update_election_setup,
)
from geography.models import ElectoralConstituency, Precinct

_STATUS_PILL_CLASSES: dict[str, str] = {
    ElectionStatus.SCHEDULED: "",
    ElectionStatus.OPEN: "green",
    ElectionStatus.CLOSED: "amber",
    ElectionStatus.DECLARED: "green",
}

_DELETE_NOUNS: dict[str, str] = {
    "elections": "election",
    "races": "race",
    "candidates": "candidate",
}


def _parse_filter_date(raw: str) -> date | None:
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        return None


def _precinct_label(precinct: Precinct) -> str:
    city = precinct.city
    county = city.county
    state = county.state
    return f"{precinct.precinct_name}, {city.city_name}, {county.county_name}, {state.state_name}"


def _precinct_groups() -> list[tuple[str, list[tuple[int, str]]]]:
    groups: dict[str, list[tuple[int, str]]] = {}
    precincts = Precinct.objects.select_related("city__county__state").order_by(
        "city__county__state__state_name",
        "city__county__county_name",
        "city__city_name",
        "precinct_name",
        "precinct_id",
    )
    for precinct in precincts:
        city = precinct.city
        county = city.county
        state = county.state
        key = f"{city.city_name} ({county.county_name}, {state.state_name} ({state.state_code}))"
        groups.setdefault(key, []).append((precinct.precinct_id, precinct.precinct_name))
    return list(groups.items())


def _constituency_choices() -> list[list[Any]]:
    constituencies = ElectoralConstituency.objects.select_related(
        "city__county__state"
    ).order_by("constituency_name", "constituency_id")
    return [
        [
            c.constituency_id,
            f"{c.constituency_name} - {c.city.city_name} ({c.city.county.county_name}, {c.city.county.state.state_code})",
        ]
        for c in constituencies
    ]


def _saved_races_payload(election_id: int) -> list[dict[str, Any]]:
    races = (
        Race.objects.filter(election_id=election_id)
        .prefetch_related(
            Prefetch(
                "candidates",
                queryset=Candidate.objects.order_by("display_order", "candidate_id"),
            ),
            "race_applicabilities",
        )
        .order_by("display_order", "race_id")
    )
    payload: list[dict[str, Any]] = []
    for race in races:
        precinct_ids = sorted(
            {ra.precinct_id for ra in race.race_applicabilities.all()}
        )
        payload.append(
            {
                "existing_race_id": str(race.race_id),
                "race": {
                    "race_title": race.name,
                    "office_name": race.office_name or "",
                    "term_length": str(race.term_length_years or ""),
                    "constituency_id": str(race.constituency_id or ""),
                    "display_order": race.display_order,
                    "precinct_ids": [str(pid) for pid in precinct_ids],
                },
                "candidates": [
                    {
                        "existing_candidate_id": str(cand.candidate_id),
                        "full_name": cand.name,
                        "party_affiliation": cand.party_affiliation or "",
                        "biography": cand.biography or "",
                        "platform_summary": cand.platform_summary or "",
                        "display_order": cand.display_order,
                    }
                    for cand in race.candidates.all()
                ],
            }
        )
    return payload


def _parse_races_json(raw: str) -> list[dict[str, Any]]:
    text = raw.strip() or "[]"
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise ElectionError({"save": "Invalid race or candidate data."}) from exc
    if not isinstance(parsed, list) or any(not isinstance(item, dict) for item in parsed):
        raise ElectionError({"save": "Invalid race or candidate data."})
    return parsed


def _merge_races_for_repopulation(
    submitted: list[dict[str, Any]], saved: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    saved_by_id = {entry["existing_race_id"]: entry for entry in saved}
    merged: list[dict[str, Any]] = []
    for entry in submitted:
        rid = str(entry.get("existing_race_id") or "")
        saved_entry = saved_by_id.get(rid)
        if saved_entry and not isinstance(entry.get("race"), dict):
            item = {**entry, "race": saved_entry["race"]}
        else:
            item = dict(entry)
        merged.append(item)
    return merged


def _freeze_state(election: Election) -> tuple[bool, str, list[int]]:
    retained_pids = sorted(
        Ballot.objects.filter(election_id=election.election_id).values_list(
            "precinct_id", flat=True
        )
    )
    if election.election_status != ElectionStatus.SCHEDULED:
        return (
            True,
            f"This election is {election.election_status} and can no longer be edited.",
            retained_pids,
        )
    if timezone.now() >= election.start_date and retained_pids:
        return (
            True,
            "Ballot sources are frozen after the election starts.",
            retained_pids,
        )
    return False, "", retained_pids


def _election_form_context(
    *,
    editing: bool,
    form_data: dict[str, Any],
    races_list: list[dict[str, Any]],
    errors: dict[str, str] | None = None,
    election: Election | None = None,
    is_frozen: bool = False,
    freeze_reason: str = "",
    retained_precinct_ids: list[int] | None = None,
) -> dict[str, Any]:
    return {
        "editing": editing,
        "election": election,
        "election_id": election.election_id if election else None,
        "form_action": "/elections/edit" if editing else "/elections/new",
        "form_data": form_data,
        "selected_precinct_ids": {str(pid) for pid in form_data.get("precinct_ids", [])},
        "retained_precinct_ids": {str(pid) for pid in (retained_precinct_ids or [])},
        "precinct_groups": _precinct_groups(),
        "constituency_choices": _constituency_choices(),
        "races_list": races_list,
        "errors": errors or {},
        "is_frozen": is_frozen,
        "freeze_reason": freeze_reason,
        "can_release_races": bool(
            election
            and (
                election.election_status
                in (ElectionStatus.CLOSED, ElectionStatus.DECLARED)
                or election.end_date <= timezone.now()
            )
        ),
    }


def _extract_election_post_data(request: HttpRequest) -> dict[str, Any]:
    return {
        "title": request.POST.get("title", ""),
        "polling_date": request.POST.get("polling_date", ""),
        "start_time": request.POST.get("start_time", ""),
        "end_date": request.POST.get("end_date", ""),
        "end_time": request.POST.get("end_time", ""),
        "time_zone": request.POST.get("time_zone") or CENTRAL_TIME_ZONE,
        "precinct_ids": request.POST.getlist("precinct_ids"),
    }


def _render_confirm_state(
    request: HttpRequest,
    *,
    confirm_title: str,
    record_name: str = "",
    action_url: str = "",
    hidden_fields: dict[str, Any] | None = None,
    blocked: str = "",
    confirm_label: str = "Confirm",
    confirm_prompt: str = "",
    back_url: str = "/elections",
    facts: list[tuple[str, Any]] | None = None,
    status: int = HTTPStatus.OK,
) -> HttpResponse:
    return render(
        request,
        "admin/election-confirm.html",
        {
            "confirm_title": confirm_title,
            "record_name": record_name,
            "action_url": action_url,
            "hidden_fields": hidden_fields or {},
            "blocked": blocked,
            "confirm_label": confirm_label,
            "confirm_prompt": confirm_prompt,
            "back_url": back_url,
            "facts": facts or [],
        },
        status=status,
    )


def _authorize_ballot_pair(
    user: Any, election_id_raw: str | None, precinct_id_raw: str | None
) -> tuple[Election, ElectionPrecinct]:
    eid = parse_positive_int(election_id_raw)
    pid = parse_positive_int(precinct_id_raw)
    if eid is None or pid is None:
        raise BallotError(
            {"ballot": "Enter a valid election or precinct ID."},
            HTTPStatus.BAD_REQUEST,
        )
    election = Election.objects.filter(election_id=eid).first()
    if election is None:
        raise BallotError({"election_id": "Election does not exist"}, HTTPStatus.NOT_FOUND)
    participation = (
        ElectionPrecinct.objects.select_related("precinct__city__county__state")
        .filter(election_id=eid, precinct_id=pid)
        .first()
    )
    if participation is None:
        raise BallotError(
            {"precinct_id": "Precinct does not participate in this election"},
            HTTPStatus.BAD_REQUEST,
        )
    if user.role == "Poll Manager":
        assigned_pid = (
            ManagerAssignment.objects.filter(
                election_id=eid, manager_id=user.user_id
            )
            .values_list("precinct_id", flat=True)
            .first()
        )
        effective_pid = assigned_pid if assigned_pid is not None else user.precinct_id
        if effective_pid != pid:
            raise BallotError(
                {"access": "Access denied for this precinct"}, HTTPStatus.FORBIDDEN
            )
    return election, participation


def _format_local_input(value: datetime) -> str:
    return f"{utc_to_central(value):%Y-%m-%dT%H:%M}"


def _ballot_detail_context(
    *,
    user: Any,
    election: Election,
    participation: ElectionPrecinct,
    ballot: Ballot | None,
    mode: str,
    notice_message: str = "",
    errors: dict[str, str] | None = None,
    local_start: str | None = None,
    local_end: str | None = None,
) -> dict[str, Any]:
    precinct = participation.precinct
    races = ballot_races_for_pair(election.election_id, precinct.precinct_id)
    now = timezone.now()
    is_activated = bool(
        ballot is not None and ballot.activation_start and ballot.activation_end
    )
    default_start = (
        _format_local_input(ballot.activation_start)
        if ballot and ballot.activation_start
        else _format_local_input(election.start_date)
    )
    default_end = (
        _format_local_input(ballot.activation_end)
        if ballot and ballot.activation_end
        else _format_local_input(election.end_date)
    )
    return {
        "mode": mode,
        "election": election,
        "precinct": precinct,
        "precinct_label": _precinct_label(precinct),
        "ballot": ballot,
        "races": races,
        "is_activated": is_activated,
        "can_generate": (
            user.role == "Administrator"
            and ballot is None
            and now < election.start_date
        ),
        "before_start": now < election.start_date,
        "start_central": format_central(election.start_date),
        "end_central": format_central(election.end_date),
        "activation_start_central": (
            format_central(ballot.activation_start)
            if ballot and ballot.activation_start
            else ""
        ),
        "activation_end_central": (
            format_central(ballot.activation_end)
            if ballot and ballot.activation_end
            else ""
        ),
        "local_start": local_start if local_start is not None else default_start,
        "local_end": local_end if local_end is not None else default_end,
        "central_time_zone": CENTRAL_TIME_ZONE,
        "notice_message": notice_message,
        "errors": errors or {},
    }


@role_required("Administrator", "Poll Manager")
def election_dashboard(request: HttpRequest) -> HttpResponse:
    """Election dashboard with elections & participating precincts tabs and filters."""
    refresh_election_statuses()
    tab = request.GET.get("tab", "").strip() or "elections"
    status_filter = request.GET.get("status", "").strip()
    date_filter = request.GET.get("date", "").strip()
    q_filter = request.GET.get("q", "").strip()
    notice = request.GET.get("notice", "").strip()
    notice_message = {
        "deleted": "Election record deleted.",
        "released": "Race results released.",
    }.get(notice, "")

    errors: dict[str, str] = {}
    http_status = HTTPStatus.OK
    if tab not in ("elections", "precincts"):
        errors["tab"] = "Select a supported election section."
        tab = "elections"
        http_status = HTTPStatus.BAD_REQUEST
    if status_filter and status_filter not in ELECTION_STATUSES:
        errors["status"] = "Select a valid filter option."
        http_status = HTTPStatus.BAD_REQUEST
    parsed_day = _parse_filter_date(date_filter) if date_filter else None
    if date_filter and parsed_day is None:
        errors["date"] = "Select a valid filter option."
        http_status = HTTPStatus.BAD_REQUEST

    election_rows: list[dict[str, Any]] = []
    precinct_rows: list[dict[str, Any]] = []
    if not errors:
        elections = list_elections(
            status=status_filter or None,
            polling_date=parsed_day,
            title=q_filter or None,
            central_date=True,
        )
        election_ids = [e.election_id for e in elections]
        ep_qs = (
            ElectionPrecinct.objects.filter(election_id__in=election_ids)
            .select_related("precinct__city__county__state")
            .order_by("precinct__precinct_name", "precinct_id")
        )
        ep_by_election: dict[int, list[ElectionPrecinct]] = {}
        for ep in ep_qs:
            ep_by_election.setdefault(ep.election_id, []).append(ep)

        race_qs = (
            Race.objects.filter(election_id__in=election_ids)
            .prefetch_related("race_applicabilities")
            .order_by("display_order", "race_id")
        )
        races_by_election: dict[int, list[Race]] = {}
        race_ids: list[int] = []
        for race in race_qs:
            races_by_election.setdefault(race.election_id, []).append(race)
            race_ids.append(race.race_id)

        released_race_ids = set(
            AuditEvent.objects.filter(
                action=AuditAction.RACE_RESULTS_RELEASED,
                table_name="race",
                row_id__in=race_ids,
            ).values_list("row_id", flat=True)
        )

        now = timezone.now()
        for election in elections:
            eps = ep_by_election.get(election.election_id, [])
            races = races_by_election.get(election.election_id, [])
            can_release_election = (
                election.election_status in (ElectionStatus.CLOSED, ElectionStatus.DECLARED)
                or election.end_date <= now
            )
            race_items = [
                {
                    "race_id": race.race_id,
                    "name": race.name,
                    "released": race.race_id in released_race_ids,
                    "can_release": can_release_election
                    and race.race_id not in released_race_ids,
                }
                for race in races
            ]
            election_rows.append(
                {
                    "election": election,
                    "start_central": format_central(election.start_date),
                    "end_central": format_central(election.end_date),
                    "status_pill": _STATUS_PILL_CLASSES.get(election.election_status, ""),
                    "precinct_count": len(eps),
                    "precincts": [ep.precinct for ep in eps],
                    "races": race_items,
                }
            )
            for ep in eps:
                pid = ep.precinct_id
                precinct_races = [
                    r.name
                    for r in races
                    if any(ra.precinct_id == pid for ra in r.race_applicabilities.all())
                ]
                precinct_rows.append(
                    {
                        "election": election,
                        "precinct": ep.precinct,
                        "precinct_label": _precinct_label(ep.precinct),
                        "start_central": format_central(election.start_date),
                        "end_central": format_central(election.end_date),
                        "status_pill": _STATUS_PILL_CLASSES.get(
                            election.election_status, ""
                        ),
                        "race_names": precinct_races,
                    }
                )

    return render(
        request,
        "admin/elections.html",
        {
            "tab": tab,
            "statuses": ELECTION_STATUSES,
            "status_filter": status_filter,
            "date_filter": date_filter,
            "q_filter": q_filter,
            "election_rows": election_rows,
            "precinct_rows": precinct_rows,
            "notice_message": notice_message,
            "errors": errors,
        },
        status=http_status,
    )


@role_required("Administrator")
def election_create(request: HttpRequest) -> HttpResponse:
    """GET/POST single-page election, precincts, races, and candidates creation."""
    if request.method == "GET":
        form_data: dict[str, Any] = {
            "title": "",
            "polling_date": "",
            "start_time": "",
            "end_date": "",
            "end_time": "",
            "time_zone": CENTRAL_TIME_ZONE,
            "precinct_ids": [],
        }
        return render(
            request,
            "admin/election-edit.html",
            _election_form_context(
                editing=False, form_data=form_data, races_list=[]
            ),
        )

    if request.method != "POST":
        return HttpResponse(status=HTTPStatus.METHOD_NOT_ALLOWED)

    form_data = _extract_election_post_data(request)
    races_list: list[dict[str, Any]] = []
    try:
        races_list = _parse_races_json(request.POST.get("races", ""))
        election = create_election_setup(request.user, form_data, races_list)
    except ElectionError as exc:
        return render(
            request,
            "admin/election-edit.html",
            _election_form_context(
                editing=False,
                form_data=form_data,
                races_list=races_list,
                errors=exc.errors,
            ),
            status=exc.status_code,
        )
    messages.success(request, f"Election '{election.name}' created.")
    return redirect("/elections")


@role_required("Administrator")
def election_edit(request: HttpRequest) -> HttpResponse:
    """GET/POST editing an election and its nested races/candidates with freeze guards."""
    raw_id = (
        request.GET.get("election_id")
        if request.method == "GET"
        else request.POST.get("election_id") or request.GET.get("election_id")
    )
    eid = parse_positive_int(raw_id)
    if eid is None:
        return _render_confirm_state(
            request,
            confirm_title="Election not selected",
            blocked="Select an existing election to edit.",
            status=HTTPStatus.BAD_REQUEST,
        )

    refresh_election_statuses(eid)
    election = Election.objects.filter(election_id=eid).first()
    if election is None:
        return _render_confirm_state(
            request,
            confirm_title="Election not found",
            blocked="This election no longer exists.",
            status=HTTPStatus.NOT_FOUND,
        )

    is_frozen, freeze_reason, retained_pids = _freeze_state(election)
    saved_races = _saved_races_payload(eid)

    if request.method == "GET":
        form_data = election_as_central_dict(election)
        return render(
            request,
            "admin/election-edit.html",
            _election_form_context(
                editing=True,
                form_data=form_data,
                races_list=saved_races,
                election=election,
                is_frozen=is_frozen,
                freeze_reason=freeze_reason,
                retained_precinct_ids=retained_pids,
            ),
        )

    if request.method != "POST":
        return HttpResponse(status=HTTPStatus.METHOD_NOT_ALLOWED)

    form_data = _extract_election_post_data(request)
    races_list: list[dict[str, Any]] = []
    try:
        races_list = _parse_races_json(request.POST.get("races", ""))
        updated, changed = update_election_setup(
            request.user, eid, form_data, races_list
        )
    except ElectionError as exc:
        if exc.status_code == HTTPStatus.NOT_FOUND:
            return _render_confirm_state(
                request,
                confirm_title="Election not found",
                blocked=exc.errors.get("save", "This election no longer exists."),
                status=HTTPStatus.NOT_FOUND,
            )
        repopulate_races = (
            _merge_races_for_repopulation(races_list, saved_races)
            if races_list
            else saved_races
        )
        return render(
            request,
            "admin/election-edit.html",
            _election_form_context(
                editing=True,
                form_data=form_data,
                races_list=repopulate_races,
                errors=exc.errors,
                election=election,
                is_frozen=is_frozen,
                freeze_reason=freeze_reason,
                retained_precinct_ids=retained_pids,
            ),
            status=exc.status_code,
        )

    msg = (
        f"Election '{updated.name}' updated."
        if changed
        else f"No changes made to '{updated.name}'."
    )
    messages.success(request, msg)
    return redirect("/elections")


def _lookup_delete_target(kind: str, record_id: int) -> tuple[str | None, str]:
    if kind == "elections":
        obj = Election.objects.filter(election_id=record_id).first()
        return (obj.name, "/elections") if obj else (None, "/elections")
    if kind == "races":
        obj = Race.objects.filter(race_id=record_id).first()
        return (
            (obj.name, f"/elections/edit?election_id={obj.election_id}")
            if obj
            else (None, "/elections")
        )
    obj = Candidate.objects.select_related("race").filter(candidate_id=record_id).first()
    return (
        (obj.name, f"/elections/edit?election_id={obj.race.election_id}")
        if obj
        else (None, "/elections")
    )


@role_required("Administrator")
def election_delete(request: HttpRequest) -> HttpResponse:
    """GET/POST confirmation to delete an election, race, or candidate."""
    params = request.GET if request.method == "GET" else request.POST
    kind = params.get("kind", "").strip()
    if kind not in _DELETE_NOUNS:
        return _render_confirm_state(
            request,
            confirm_title="Delete record",
            blocked="Select a supported election section.",
            status=HTTPStatus.BAD_REQUEST,
        )
    noun = _DELETE_NOUNS[kind]
    rid = parse_positive_int(params.get("record_id"))
    if rid is None:
        return _render_confirm_state(
            request,
            confirm_title=f"Delete {noun}",
            blocked=f"Select an existing {noun} to delete.",
            status=HTTPStatus.BAD_REQUEST,
        )

    refresh_election_statuses()
    name, back_url = _lookup_delete_target(kind, rid)
    if name is None:
        return _render_confirm_state(
            request,
            confirm_title=f"Delete {noun}",
            blocked=f"This {noun} no longer exists.",
            back_url=back_url,
            status=HTTPStatus.NOT_FOUND,
        )

    blocked = delete_blocker(kind, rid) or ""
    if request.method == "GET":
        return _render_confirm_state(
            request,
            confirm_title=f"Delete {noun}",
            record_name=name,
            action_url="/elections/delete",
            hidden_fields={"kind": kind, "record_id": rid},
            blocked=blocked,
            confirm_label=f"Delete {noun}",
            confirm_prompt="This action cannot be undone.",
            back_url=back_url,
        )

    if request.method != "POST":
        return HttpResponse(status=HTTPStatus.METHOD_NOT_ALLOWED)

    try:
        deleted_name = delete_record(request.user, kind, rid)
    except ElectionError as exc:
        msg = exc.errors.get("save") or next(iter(exc.errors.values()), "")
        return _render_confirm_state(
            request,
            confirm_title=f"Delete {noun}",
            record_name=name,
            action_url="/elections/delete",
            hidden_fields={"kind": kind, "record_id": rid},
            blocked=msg,
            back_url=back_url,
            status=exc.status_code,
        )

    messages.success(request, f"Deleted {noun} '{deleted_name}'.")
    return redirect("/elections?notice=deleted")


@role_required("Administrator")
def race_release(request: HttpRequest) -> HttpResponse:
    """GET/POST confirmation to release race results via email to eligible voters."""
    params = request.GET if request.method == "GET" else request.POST
    rid = parse_positive_int(params.get("race_id"))
    if rid is None:
        return _render_confirm_state(
            request,
            confirm_title="Release race results",
            blocked="Select an existing race to release.",
            status=HTTPStatus.BAD_REQUEST,
        )

    race = Race.objects.select_related("election").filter(race_id=rid).first()
    if race is None:
        return _render_confirm_state(
            request,
            confirm_title="Release race results",
            blocked="This race no longer exists.",
            status=HTTPStatus.NOT_FOUND,
        )

    refresh_election_statuses(race.election_id)
    race.election.refresh_from_db()
    blocked = release_blocker(rid) or ""
    eligible_count = ElectionEligibility.objects.filter(
        election_id=race.election_id
    ).count()
    facts = [
        ("Election", race.election.name),
        ("Election closes (CST)", format_central(race.election.end_date)),
        ("Eligible voters", eligible_count),
    ]

    if request.method == "GET":
        return _render_confirm_state(
            request,
            confirm_title="Release race results",
            record_name=race.name,
            action_url="/elections/races/release",
            hidden_fields={"race_id": rid},
            blocked=blocked,
            confirm_label="Release results",
            confirm_prompt="Confirm this race is ready to email results to eligible voters.",
            back_url="/elections",
            facts=facts,
        )

    if request.method != "POST":
        return HttpResponse(status=HTTPStatus.METHOD_NOT_ALLOWED)

    try:
        sent = release_race_results(request.user, rid)
    except ElectionError as exc:
        msg = exc.errors.get("save") or next(iter(exc.errors.values()), "")
        return _render_confirm_state(
            request,
            confirm_title="Release race results",
            record_name=race.name,
            action_url="/elections/races/release",
            hidden_fields={"race_id": rid},
            blocked=msg,
            back_url="/elections",
            facts=facts,
            status=exc.status_code,
        )

    messages.success(
        request,
        f"Released results for '{race.name}' ({sent} email(s) sent).",
    )
    return redirect("/elections?notice=released")


@role_required("Administrator", "Poll Manager")
def ballot_list(request: HttpRequest) -> HttpResponse:
    """List ballot pairs or show detail/activation screen for a specific pair."""
    raw_eid = request.GET.get("election_id", "").strip()
    raw_pid = request.GET.get("precinct_id", "").strip()
    if raw_eid or raw_pid:
        try:
            election, participation = _authorize_ballot_pair(
                request.user, raw_eid, raw_pid
            )
        except BallotError as exc:
            return _render_confirm_state(
                request,
                confirm_title="Precinct ballot",
                blocked=next(iter(exc.errors.values())),
                back_url="/ballots",
                status=exc.status_code,
            )
        refresh_election_statuses(election.election_id)
        election.refresh_from_db()
        ballot = Ballot.objects.filter(
            election_id=election.election_id,
            precinct_id=participation.precinct_id,
        ).first()
        notice = request.GET.get("notice", "").strip()
        notice_message = {
            "activated": "Ballot activated successfully.",
            "deactivated": "Ballot deactivated successfully.",
        }.get(notice, "")
        return render(
            request,
            "all/ballot-detail.html",
            _ballot_detail_context(
                user=request.user,
                election=election,
                participation=participation,
                ballot=ballot,
                mode="detail",
                notice_message=notice_message,
            ),
        )

    election_name = request.GET.get("election_name", "").strip()
    precinct_search = request.GET.get("precinct_search", "").strip()
    if max(len(election_name), len(precinct_search)) > 255:
        return render(
            request,
            "all/ballots.html",
            {
                "creating": False,
                "pairs": [],
                "election_name": election_name[:255],
                "precinct_search": precinct_search[:255],
                "errors": {"filter": "Enter at most 255 characters per filter."},
            },
            status=HTTPStatus.BAD_REQUEST,
        )

    qs = ElectionPrecinct.objects.select_related(
        "election", "precinct__city__county__state"
    ).order_by(
        "election__name",
        "election__election_id",
        "precinct__precinct_name",
        "precinct__precinct_id",
    )
    if election_name:
        qs = qs.filter(election__name__icontains=election_name)

    assignments: dict[int, int] = {}
    if request.user.role == "Poll Manager":
        assignments = dict(
            ManagerAssignment.objects.filter(
                manager_id=request.user.user_id
            ).values_list("election_id", "precinct_id")
        )

    filtered: list[ElectionPrecinct] = []
    search_lower = precinct_search.lower()
    for ep in qs:
        if request.user.role == "Poll Manager":
            allowed_pid = assignments.get(ep.election_id, request.user.precinct_id)
            if allowed_pid != ep.precinct_id:
                continue
        label = _precinct_label(ep.precinct)
        if search_lower and search_lower not in label.lower():
            continue
        filtered.append(ep)

    election_ids = {ep.election_id for ep in filtered}
    ballots_by_pair = {
        (b.election_id, b.precinct_id): b
        for b in Ballot.objects.filter(election_id__in=election_ids)
    }
    race_counts = {
        (row["election_id"], row["precinct_id"]): row["total"]
        for row in RaceApplicability.objects.filter(election_id__in=election_ids)
        .values("election_id", "precinct_id")
        .annotate(total=Count("race_id", distinct=True))
    }

    pairs = []
    for ep in filtered:
        ballot = ballots_by_pair.get((ep.election_id, ep.precinct_id))
        activated = bool(ballot and ballot.activation_start and ballot.activation_end)
        pairs.append(
            {
                "election_id": ep.election_id,
                "precinct_id": ep.precinct_id,
                "election_name": ep.election.name,
                "precinct_label": _precinct_label(ep.precinct),
                "polling_date": f"{utc_to_central(ep.election.start_date):%Y-%m-%d}",
                "race_count": race_counts.get((ep.election_id, ep.precinct_id), 0),
                "created": ballot is not None,
                "activated": activated,
            }
        )

    return render(
        request,
        "all/ballots.html",
        {
            "creating": False,
            "pairs": pairs,
            "election_name": election_name,
            "precinct_search": precinct_search,
        },
    )


@role_required("Administrator")
def ballot_new(request: HttpRequest) -> HttpResponse:
    """List ungenerated (election, precinct) pairs before election start."""
    refresh_election_statuses()
    now = timezone.now()
    existing_pairs = set(Ballot.objects.values_list("election_id", "precinct_id"))
    qs = (
        ElectionPrecinct.objects.filter(election__start_date__gt=now)
        .select_related("election", "precinct__city__county__state")
        .order_by(
            "election__name",
            "election__election_id",
            "precinct__precinct_name",
            "precinct__precinct_id",
        )
    )
    pairs = [
        {
            "election_id": ep.election_id,
            "precinct_id": ep.precinct_id,
            "election_name": ep.election.name,
            "precinct_label": _precinct_label(ep.precinct),
            "start_central": format_central(ep.election.start_date),
            "end_central": format_central(ep.election.end_date),
        }
        for ep in qs
        if (ep.election_id, ep.precinct_id) not in existing_pairs
    ]
    return render(
        request,
        "all/ballots.html",
        {"creating": True, "pairs": pairs},
    )


@role_required("Administrator", "Poll Manager")
def ballot_preview(request: HttpRequest) -> HttpResponse:
    """Preview races & candidates for (election_id, precinct_id) + generate action for Admin."""
    try:
        election, participation = _authorize_ballot_pair(
            request.user,
            request.GET.get("election_id"),
            request.GET.get("precinct_id"),
        )
    except BallotError as exc:
        return _render_confirm_state(
            request,
            confirm_title="Ballot preview",
            blocked=next(iter(exc.errors.values())),
            back_url="/ballots",
            status=exc.status_code,
        )

    refresh_election_statuses(election.election_id)
    election.refresh_from_db()
    ballot = Ballot.objects.filter(
        election_id=election.election_id,
        precinct_id=participation.precinct_id,
    ).first()
    return render(
        request,
        "all/ballot-detail.html",
        _ballot_detail_context(
            user=request.user,
            election=election,
            participation=participation,
            ballot=ballot,
            mode="preview",
        ),
    )


@role_required("Administrator")
@require_POST
def ballot_generate(request: HttpRequest) -> HttpResponse:
    """Create a precinct Ballot before election start and redirect to detail."""
    raw_eid = request.POST.get("election_id")
    raw_pid = request.POST.get("precinct_id")
    eid = parse_positive_int(raw_eid)
    pid = parse_positive_int(raw_pid)
    if eid is None or pid is None:
        return _render_confirm_state(
            request,
            confirm_title="Prepare ballot",
            blocked="Enter a valid election or precinct ID.",
            back_url="/ballots",
            status=HTTPStatus.BAD_REQUEST,
        )
    try:
        generate_ballot(request.user, eid, pid)
    except BallotError as exc:
        try:
            election, participation = _authorize_ballot_pair(
                request.user, str(eid), str(pid)
            )
        except BallotError:
            return _render_confirm_state(
                request,
                confirm_title="Prepare ballot",
                blocked=next(iter(exc.errors.values())),
                back_url="/ballots",
                status=exc.status_code,
            )
        ballot = Ballot.objects.filter(election_id=eid, precinct_id=pid).first()
        return render(
            request,
            "all/ballot-detail.html",
            _ballot_detail_context(
                user=request.user,
                election=election,
                participation=participation,
                ballot=ballot,
                mode="preview",
                errors=exc.errors,
            ),
            status=exc.status_code,
        )

    messages.success(request, "Ballot prepared successfully.")
    return redirect(f"/ballots?election_id={eid}&precinct_id={pid}")


@role_required("Administrator", "Poll Manager")
@require_POST
def ballot_activate(request: HttpRequest) -> HttpResponse:
    """Activate or deactivate a precinct ballot window (Central Time -> UTC)."""
    raw_eid = request.POST.get("election_id")
    raw_pid = request.POST.get("precinct_id")
    eid = parse_positive_int(raw_eid)
    pid = parse_positive_int(raw_pid)
    if eid is None or pid is None:
        return _render_confirm_state(
            request,
            confirm_title="Ballot activation",
            blocked="Enter a valid election or precinct ID.",
            back_url="/ballots",
            status=HTTPStatus.BAD_REQUEST,
        )

    action = request.POST.get("action", "activate").strip().lower()
    local_start = (
        request.POST.get("local_start")
        or request.POST.get("activation_start")
        or ""
    )
    local_end = (
        request.POST.get("local_end")
        or request.POST.get("activation_end")
        or ""
    )
    tz_name = request.POST.get("time_zone") or CENTRAL_TIME_ZONE

    try:
        if action in ("deactivate", "clear"):
            deactivate_ballot(request.user, eid, pid)
            notice = "deactivated"
        elif action in ("activate", "set", ""):
            activate_ballot(request.user, eid, pid, local_start, local_end, tz_name)
            notice = "activated"
        else:
            raise BallotError(
                {"action": "Choose activate or deactivate."}, HTTPStatus.BAD_REQUEST
            )
    except BallotError as exc:
        try:
            election, participation = _authorize_ballot_pair(
                request.user, str(eid), str(pid)
            )
        except BallotError:
            return _render_confirm_state(
                request,
                confirm_title="Ballot activation",
                blocked=next(iter(exc.errors.values())),
                back_url="/ballots",
                status=exc.status_code,
            )
        ballot = Ballot.objects.filter(election_id=eid, precinct_id=pid).first()
        return render(
            request,
            "all/ballot-detail.html",
            _ballot_detail_context(
                user=request.user,
                election=election,
                participation=participation,
                ballot=ballot,
                mode="detail",
                errors=exc.errors,
                local_start=local_start,
                local_end=local_end,
            ),
            status=exc.status_code,
        )

    return redirect(f"/ballots?election_id={eid}&precinct_id={pid}&notice={notice}")
