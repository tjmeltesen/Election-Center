"""Administrator views for geographic hierarchy, precincts, ZIP+4 coverage, and managers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

from django.contrib import messages
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.models import Account
from common.auth import role_required
from common.validators import parse_positive_int
from elections.models import ElectionPrecinct
from geography.models import City, County, ElectoralConstituency, Precinct, PrecinctProfile, State
from geography.services import (
    GEOGRAPHY_LEVELS,
    GEOGRAPHY_PARENTS,
    PROFILE_FIELDS,
    GeographyError,
    PrecinctError,
    add_zip_coverage,
    assign_precinct_manager,
    city_choices,
    count_assignments,
    count_assigned_voters,
    create_city,
    create_constituency,
    create_county,
    create_precinct,
    create_state,
    delete_blocker,
    delete_city,
    delete_constituency,
    delete_county,
    delete_precinct,
    delete_state,
    dependency_note,
    elections_underway,
    get_city,
    get_constituency,
    get_county,
    get_precinct,
    get_state,
    list_cities,
    list_constituencies,
    list_counties,
    list_states,
    parent_choices,
    parse_zip_range,
    precinct_managers,
    remove_zip_coverage,
    save_precinct_profile,
    snapshot_started_elections,
    unassign_precinct_manager,
    update_city,
    update_constituency,
    update_county,
    update_precinct,
    update_state,
    warnings_by_unit,
    zip_ranges_for_precinct,
)

LEVEL_TABS: list[tuple[str, str]] = [
    ("state", "States"),
    ("county", "Counties"),
    ("city", "Cities"),
    ("constituency", "Constituencies"),
    ("precinct", "Precincts"),
]

LEVEL_PLURALS: dict[str, str] = {
    "state": "states",
    "county": "counties",
    "city": "cities",
    "constituency": "constituencies",
    "precinct": "precincts",
}

_COUNT_SINGULARS: dict[str, str] = {
    "counties": "county",
    "cities": "city",
    "constituencies": "constituency",
    "precincts": "precinct",
    "voters": "voter",
}

_CHILD_LEVELS: dict[str, str] = {
    "state": "county",
    "county": "city",
    "city": "precinct",
}

_UNIT_LOADERS: dict[str, Callable[[int], Any]] = {
    "state": get_state,
    "county": get_county,
    "city": get_city,
    "constituency": get_constituency,
    "precinct": get_precinct,
}

_DELETERS: dict[str, Callable[..., str]] = {
    "state": delete_state,
    "county": delete_county,
    "city": delete_city,
    "constituency": delete_constituency,
    "precinct": delete_precinct,
}


@dataclass(frozen=True)
class AssignmentPill:
    """Count badge rendered on a geography row."""

    label: str
    amber: bool = False


def _actor_id(request: HttpRequest) -> int:
    return int(request.user.pk)


def _message_page(
    request: HttpRequest, title: str, message: str, status: int
) -> HttpResponse:
    return render(
        request,
        "all/message.html",
        {"title": title, "message": message},
        status=status,
    )


def _unit_name(level: str, unit: Any) -> str:
    if level == "state":
        return str(unit.state_name)
    if level == "county":
        return str(unit.county_name)
    if level == "city":
        return str(unit.city_name)
    if level == "constituency":
        return str(unit.constituency_name)
    return str(unit.precinct_name)


def _unit_form_values(level: str, unit: Any) -> dict[str, str]:
    if level == "state":
        return {"name": unit.state_name, "code": unit.state_code}
    if level == "county":
        return {"name": unit.county_name, "parent_id": str(unit.state_id)}
    if level == "city":
        return {"name": unit.city_name, "parent_id": str(unit.county_id)}
    if level == "constituency":
        return {"name": unit.constituency_name, "parent_id": str(unit.city_id)}
    return {
        "name": unit.precinct_name,
        "parent_id": str(unit.city_id),
        "constituency_id": str(unit.constituency_id or ""),
    }


def _constituencies_by_city() -> dict[int, list[dict[str, Any]]]:
    grouped: dict[int, list[dict[str, Any]]] = {}
    for item in ElectoralConstituency.objects.all():
        grouped.setdefault(item.city_id, []).append(
            {"id": item.constituency_id, "name": item.constituency_name}
        )
    return grouped


def _unit_pills(
    level: str,
    unit_id: int,
    counts: dict[str, dict[int, int]],
    covered_codes: int = 0,
) -> list[AssignmentPill]:
    pills: list[AssignmentPill] = []
    for kind, by_id in counts.items():
        total = by_id.get(unit_id, 0)
        noun = _COUNT_SINGULARS[kind] if total == 1 else kind
        pills.append(
            AssignmentPill(
                label=f"{total} {noun}",
                amber=(total == 0 and kind != "voters"),
            )
        )
    if level == "precinct":
        if covered_codes == 0:
            pills.append(AssignmentPill(label="no zip codes covered", amber=True))
        else:
            noun = "code" if covered_codes == 1 else "codes"
            pills.append(AssignmentPill(label=f"{covered_codes} zip {noun} covered"))
    return pills


def _row_links(level: str, unit_id: int) -> list[tuple[str, str]]:
    links: list[tuple[str, str]] = []
    child = _CHILD_LEVELS.get(level)
    if child is not None:
        links.append(
            (
                f"View {LEVEL_PLURALS[child]}",
                f"/geography?level={child}&{level}_id={unit_id}",
            )
        )
    if level == "city":
        links.append(("Constituencies", f"/geography?level=constituency&city_id={unit_id}"))
    if level == "precinct":
        links.append(("Manage", f"/precincts/manage?precinct_id={unit_id}"))
    return links


def _precinct_row_extras() -> tuple[
    dict[int, str],
    dict[int, int],
    dict[int, list[str]],
]:
    profiles = {
        p.precinct_id: p.polling_location
        for p in PrecinctProfile.objects.all()
    }
    coverage_counts: dict[int, int] = {}
    for pid in Precinct.objects.values_list("precinct_id", flat=True):
        coverage_counts[pid] = 0
    from django.db.models import Count
    from geography.models import PrecinctZipCoverage

    for pid, total in (
        PrecinctZipCoverage.objects.values("precinct_id")
        .annotate(total=Count("pk"))
        .values_list("precinct_id", "total")
    ):
        coverage_counts[pid] = total

    manager_names: dict[int, list[str]] = {}
    for acc in Account.objects.filter(
        role="Poll Manager", precinct_id__isnull=False
    ).order_by("name", "user_id"):
        if acc.precinct_id is not None:
            manager_names.setdefault(acc.precinct_id, []).append(acc.name or str(acc.pk))
    return profiles, coverage_counts, manager_names


def _build_dashboard_rows(
    level: str,
    *,
    state_filter: int | None,
    county_filter: int | None,
    city_filter: int | None,
) -> list[dict[str, Any]]:
    counts = count_assignments(level)
    warnings = warnings_by_unit(level)
    rows: list[dict[str, Any]] = []

    if level == "state":
        for unit in list_states():
            pills = _unit_pills(level, unit.state_id, counts)
            rows.append(
                {
                    "id": unit.state_id,
                    "name": unit.state_name,
                    "code": unit.state_code,
                    "parent_id": "",
                    "pills": pills,
                    "has_warning": unit.state_id in warnings or any(p.amber for p in pills),
                    "links": _row_links(level, unit.state_id),
                }
            )
    elif level == "county":
        for unit in list_counties(state_filter):
            pills = _unit_pills(level, unit.county_id, counts)
            rows.append(
                {
                    "id": unit.county_id,
                    "name": unit.county_name,
                    "parent_id": str(unit.state_id),
                    "pills": pills,
                    "has_warning": unit.county_id in warnings or any(p.amber for p in pills),
                    "links": _row_links(level, unit.county_id),
                }
            )
    elif level == "city":
        for unit in list_cities(county_filter):
            pills = _unit_pills(level, unit.city_id, counts)
            rows.append(
                {
                    "id": unit.city_id,
                    "name": unit.city_name,
                    "parent_id": str(unit.county_id),
                    "pills": pills,
                    "has_warning": unit.city_id in warnings or any(p.amber for p in pills),
                    "links": _row_links(level, unit.city_id),
                }
            )
    elif level == "constituency":
        for unit in list_constituencies(city_filter):
            pills = _unit_pills(level, unit.constituency_id, counts)
            rows.append(
                {
                    "id": unit.constituency_id,
                    "name": unit.constituency_name,
                    "parent_id": str(unit.city_id),
                    "pills": pills,
                    "has_warning": unit.constituency_id in warnings or any(p.amber for p in pills),
                    "links": _row_links(level, unit.constituency_id),
                }
            )
    else:
        snapshot_started_elections()
        profiles, coverage_counts, manager_names = _precinct_row_extras()
        const_by_city = _constituencies_by_city()
        qs = Precinct.objects.select_related("constituency").all()
        if city_filter is not None:
            qs = qs.filter(city_id=city_filter)
        for unit in qs:
            pid = unit.precinct_id
            covered = coverage_counts.get(pid, 0)
            mgrs = manager_names.get(pid, [])
            pills = _unit_pills(level, pid, counts, covered_codes=covered)
            city_consts = list(const_by_city.get(unit.city_id, []))
            if unit.constituency is not None and unit.constituency.city_id != unit.city_id:
                city_consts.append(
                    {
                        "id": unit.constituency_id,
                        "name": f"{unit.constituency.constituency_name} (different city)",
                    }
                )
            rows.append(
                {
                    "id": pid,
                    "name": unit.precinct_name,
                    "parent_id": str(unit.city_id),
                    "constituency_id": str(unit.constituency_id or ""),
                    "constituency_options": city_consts,
                    "polling_location": profiles.get(pid, ""),
                    "manager_names": mgrs,
                    "pills": pills,
                    "has_warning": pid in warnings or not mgrs or any(p.amber for p in pills),
                    "links": _row_links(level, pid),
                }
            )
    return rows


@role_required("Administrator")
@require_GET
def geography_dashboard(request: HttpRequest) -> HttpResponse:
    """Render the Administrator geography dashboard with level tabs and inline editing."""
    raw_level = (request.GET.get("level") or "").strip() or "state"
    errors: dict[str, str] = {}
    if raw_level not in GEOGRAPHY_LEVELS:
        errors["level"] = "Select a supported geographic level."
        return render(
            request,
            "admin/geography.html",
            {
                "level": "state",
                "level_tabs": LEVEL_TABS,
                "level_plural": LEVEL_PLURALS["state"],
                "parent_level": None,
                "parent_label": "Code",
                "parent_choices": [],
                "rows": [],
                "errors": errors,
                "warnings_only": False,
                "active_parent_id": "",
                "filter_param": "",
                "add_url": "/geography/new?level=state",
                "add_label": "Add state",
            },
            status=HTTPStatus.BAD_REQUEST,
        )

    level = raw_level
    parent_level = GEOGRAPHY_PARENTS.get(level)
    filter_param = f"{parent_level}_id" if parent_level else ""
    raw_parent = (request.GET.get(filter_param) or "").strip() if filter_param else ""
    parsed_parent: int | None = None
    if raw_parent:
        parsed_parent = parse_positive_int(raw_parent)
        if parsed_parent is None:
            errors["parent_id"] = "Select a valid option from the list."

    state_filter = parsed_parent if level == "county" else None
    county_filter = parsed_parent if level == "city" else None
    city_filter = parsed_parent if level in ("precinct", "constituency") else None

    warnings_only = request.GET.get("warnings_only") in ("1", "true", "on")
    rows = (
        []
        if errors
        else _build_dashboard_rows(
            level,
            state_filter=state_filter,
            county_filter=county_filter,
            city_filter=city_filter,
        )
    )
    active_parent_id = str(parsed_parent) if parsed_parent is not None else ""
    unassigned_voters: int | None = None
    if level == "precinct" and not errors:
        unassigned_voters = Account.objects.filter(
            role="Voter", precinct_id__isnull=True
        ).count()

    if level == "precinct":
        add_url = (
            f"/precincts/new?city_id={active_parent_id}"
            if active_parent_id
            else "/precincts/new"
        )
    else:
        add_url = (
            f"/geography/new?level={level}&parent_id={active_parent_id}"
            if active_parent_id
            else f"/geography/new?level={level}"
        )

    return render(
        request,
        "admin/geography.html",
        {
            "level": level,
            "level_tabs": LEVEL_TABS,
            "level_plural": LEVEL_PLURALS[level],
            "parent_level": parent_level,
            "parent_label": parent_level.capitalize() if parent_level else "Code",
            "parent_choices": parent_choices(level),
            "filter_param": filter_param,
            "active_parent_id": active_parent_id,
            "warnings_only": warnings_only,
            "rows": rows,
            "has_visible_rows": any(
                not warnings_only or row["has_warning"] for row in rows
            ),
            "constituencies_by_city": (
                _constituencies_by_city() if level == "precinct" else {}
            ),
            "unassigned_voters": unassigned_voters,
            "add_url": add_url,
            "add_label": f"Add {level}",
            "errors": errors,
        },
        status=HTTPStatus.BAD_REQUEST if errors else HTTPStatus.OK,
    )


def _create_unit_from_post(
    level: str, request: HttpRequest, actor_id: int
) -> None:
    name = request.POST.get("name", "")
    code = request.POST.get("code", "")
    parent_id = parse_positive_int(request.POST.get("parent_id")) or 0
    if level == "state":
        create_state(code, name, actor_user_id=actor_id)
    elif level == "county":
        create_county(parent_id, name, actor_user_id=actor_id)
    elif level == "city":
        create_city(parent_id, name, actor_user_id=actor_id)
    elif level == "constituency":
        create_constituency(parent_id, name, actor_user_id=actor_id)
    else:
        raw_const = (request.POST.get("constituency_id") or "").strip()
        const_id = (parse_positive_int(raw_const) or 0) if raw_const else None
        create_precinct(
            parent_id, name, constituency_id=const_id, actor_user_id=actor_id
        )


@role_required("Administrator")
@require_http_methods(["GET", "POST"])
def geography_new(request: HttpRequest) -> HttpResponse:
    """Create a geographic unit at any supported level."""
    if request.method == "GET":
        level = (request.GET.get("level") or "").strip()
        if level not in GEOGRAPHY_LEVELS:
            return _message_page(
                request,
                "Invalid Request",
                "Select a supported geographic level.",
                HTTPStatus.BAD_REQUEST,
            )
        picked_parent = parse_positive_int(request.GET.get("parent_id"))
        city_int = picked_parent if level == "precinct" else None
        const_map = _constituencies_by_city() if level == "precinct" else {}
        return render(
            request,
            "admin/geography-edit.html",
            {
                "editing": False,
                "level": level,
                "level_label": GEOGRAPHY_LEVELS[level],
                "parent_level": GEOGRAPHY_PARENTS.get(level),
                "parent_choices": parent_choices(level),
                "constituency_options": const_map.get(city_int, []) if city_int else [],
                "constituencies_by_city": const_map,
                "values": {
                    "name": "",
                    "code": "",
                    "parent_id": str(picked_parent) if picked_parent else "",
                    "constituency_id": "",
                },
                "errors": {},
                "back_url": f"/geography?level={level}",
            },
        )

    level = (request.POST.get("level") or "").strip()
    if level not in GEOGRAPHY_LEVELS:
        return _message_page(
            request,
            "Invalid Request",
            "Select a supported geographic level.",
            HTTPStatus.BAD_REQUEST,
        )
    values = {
        "name": request.POST.get("name", ""),
        "code": request.POST.get("code", ""),
        "parent_id": request.POST.get("parent_id", ""),
        "constituency_id": request.POST.get("constituency_id", ""),
    }
    try:
        _create_unit_from_post(level, request, _actor_id(request))
    except GeographyError as exc:
        city_int = parse_positive_int(values["parent_id"]) if level == "precinct" else None
        const_map = _constituencies_by_city() if level == "precinct" else {}
        return render(
            request,
            "admin/geography-edit.html",
            {
                "editing": False,
                "level": level,
                "level_label": GEOGRAPHY_LEVELS[level],
                "parent_level": GEOGRAPHY_PARENTS.get(level),
                "parent_choices": parent_choices(level),
                "constituency_options": const_map.get(city_int, []) if city_int else [],
                "constituencies_by_city": const_map,
                "values": values,
                "errors": exc.errors,
                "back_url": f"/geography?level={level}",
            },
            status=exc.status_code,
        )
    except PermissionError:
        return _message_page(
            request,
            "Access Denied",
            "Administrator access is required.",
            HTTPStatus.FORBIDDEN,
        )
    messages.success(request, f"{GEOGRAPHY_LEVELS[level]} added.")
    return redirect(f"/geography?level={level}")


def _update_unit_from_post(
    level: str, unit_id: int, request: HttpRequest, actor_id: int
) -> tuple[Any, bool]:
    name = request.POST.get("name")
    parent_supplied = "parent_id" in request.POST
    parent_val = (
        (parse_positive_int(request.POST.get("parent_id")) or 0)
        if parent_supplied
        else None
    )
    if level == "state":
        return update_state(
            unit_id,
            state_code=request.POST.get("code"),
            state_name=name,
            actor_user_id=actor_id,
        )
    if level == "county":
        return update_county(
            unit_id,
            state_id=parent_val,
            county_name=name,
            actor_user_id=actor_id,
        )
    if level == "city":
        return update_city(
            unit_id,
            county_id=parent_val,
            city_name=name,
            actor_user_id=actor_id,
        )
    if level == "constituency":
        return update_constituency(
            unit_id,
            city_id=parent_val,
            constituency_name=name,
            actor_user_id=actor_id,
        )
    kwargs: dict[str, Any] = {
        "city_id": parent_val,
        "precinct_name": name,
        "actor_user_id": actor_id,
    }
    if "constituency_id" in request.POST:
        raw_const = (request.POST.get("constituency_id") or "").strip()
        kwargs["constituency_id"] = (parse_positive_int(raw_const) or 0) if raw_const else None
    return update_precinct(unit_id, **kwargs)


@role_required("Administrator")
@require_http_methods(["GET", "POST"])
def geography_edit(request: HttpRequest) -> HttpResponse:
    """Edit an existing geographic unit or process an inline row save."""
    source = request.GET if request.method == "GET" else request.POST
    level = (source.get("level") or "").strip()
    if level not in GEOGRAPHY_LEVELS:
        return _message_page(
            request,
            "Invalid Request",
            "Select a supported geographic level.",
            HTTPStatus.BAD_REQUEST,
        )
    noun = GEOGRAPHY_LEVELS[level].lower()
    unit_id = parse_positive_int(source.get("unit_id"))
    if unit_id is None:
        return _message_page(
            request,
            "Invalid Request",
            f"Select an existing {noun} to edit.",
            HTTPStatus.BAD_REQUEST,
        )

    if request.method == "GET":
        unit = _UNIT_LOADERS[level](unit_id)
        if unit is None:
            return _message_page(
                request,
                "Not Found",
                f"This {noun} no longer exists.",
                HTTPStatus.NOT_FOUND,
            )
        values = _unit_form_values(level, unit)
        const_map = _constituencies_by_city() if level == "precinct" else {}
        city_int = parse_positive_int(values.get("parent_id")) if level == "precinct" else None
        return render(
            request,
            "admin/geography-edit.html",
            {
                "editing": True,
                "level": level,
                "level_label": GEOGRAPHY_LEVELS[level],
                "unit_id": unit_id,
                "parent_level": GEOGRAPHY_PARENTS.get(level),
                "parent_choices": parent_choices(level),
                "constituency_options": const_map.get(city_int, []) if city_int else [],
                "constituencies_by_city": const_map,
                "values": values,
                "dependency_note": dependency_note(level, unit_id),
                "delete_url": f"/geography/delete?level={level}&unit_id={unit_id}",
                "back_url": f"/geography?level={level}",
                "errors": {},
            },
        )

    values = {
        "name": request.POST.get("name", ""),
        "code": request.POST.get("code", ""),
        "parent_id": request.POST.get("parent_id", ""),
        "constituency_id": request.POST.get("constituency_id", ""),
    }
    try:
        _, changed = _update_unit_from_post(level, unit_id, request, _actor_id(request))
    except GeographyError as exc:
        if exc.status_code == HTTPStatus.NOT_FOUND:
            return _message_page(
                request,
                "Not Found",
                exc.errors.get("save", f"This {noun} no longer exists."),
                HTTPStatus.NOT_FOUND,
            )
        unit = _UNIT_LOADERS[level](unit_id)
        if not values["parent_id"] and unit is not None:
            values["parent_id"] = _unit_form_values(level, unit).get("parent_id", "")
        const_map = _constituencies_by_city() if level == "precinct" else {}
        city_int = parse_positive_int(values.get("parent_id")) if level == "precinct" else None
        return render(
            request,
            "admin/geography-edit.html",
            {
                "editing": True,
                "level": level,
                "level_label": GEOGRAPHY_LEVELS[level],
                "unit_id": unit_id,
                "parent_level": GEOGRAPHY_PARENTS.get(level),
                "parent_choices": parent_choices(level),
                "constituency_options": const_map.get(city_int, []) if city_int else [],
                "constituencies_by_city": const_map,
                "values": values,
                "dependency_note": dependency_note(level, unit_id),
                "delete_url": f"/geography/delete?level={level}&unit_id={unit_id}",
                "back_url": f"/geography?level={level}",
                "errors": exc.errors,
            },
            status=exc.status_code,
        )
    except PermissionError:
        return _message_page(
            request,
            "Access Denied",
            "Administrator access is required.",
            HTTPStatus.FORBIDDEN,
        )

    msg = f"{GEOGRAPHY_LEVELS[level]} updated." if changed else "No changes were needed."
    messages.success(request, msg)
    return redirect(f"/geography?level={level}")


@role_required("Administrator")
@require_http_methods(["GET", "POST"])
def geography_delete(request: HttpRequest) -> HttpResponse:
    """Confirm and delete an unused geographic unit."""
    source = request.GET if request.method == "GET" else request.POST
    level = (source.get("level") or "").strip()
    if level not in GEOGRAPHY_LEVELS:
        return _message_page(
            request,
            "Invalid Request",
            "Select a supported geographic level.",
            HTTPStatus.BAD_REQUEST,
        )
    noun = GEOGRAPHY_LEVELS[level].lower()
    unit_id = parse_positive_int(source.get("unit_id"))
    if unit_id is None:
        return _message_page(
            request,
            "Invalid Request",
            f"Select an existing {noun} to delete.",
            HTTPStatus.BAD_REQUEST,
        )

    if request.method == "GET":
        unit = _UNIT_LOADERS[level](unit_id)
        if unit is None:
            return _message_page(
                request,
                "Not Found",
                f"This {noun} no longer exists.",
                HTTPStatus.NOT_FOUND,
            )
        return render(
            request,
            "admin/geography-delete.html",
            {
                "level": level,
                "level_label": GEOGRAPHY_LEVELS[level],
                "unit_id": unit_id,
                "unit_name": _unit_name(level, unit),
                "blocked": delete_blocker(level, unit_id) or "",
                "back_url": f"/geography?level={level}",
                "errors": {},
            },
        )

    try:
        deleted_name = _DELETERS[level](unit_id, actor_user_id=_actor_id(request))
    except GeographyError as exc:
        if exc.status_code == HTTPStatus.NOT_FOUND:
            return _message_page(
                request,
                "Not Found",
                exc.errors.get("save", f"This {noun} no longer exists."),
                HTTPStatus.NOT_FOUND,
            )
        unit = _UNIT_LOADERS[level](unit_id)
        return render(
            request,
            "admin/geography-delete.html",
            {
                "level": level,
                "level_label": GEOGRAPHY_LEVELS[level],
                "unit_id": unit_id,
                "unit_name": _unit_name(level, unit) if unit is not None else "",
                "blocked": exc.errors.get("save", ""),
                "back_url": f"/geography?level={level}",
                "errors": exc.errors,
            },
            status=exc.status_code,
        )
    except PermissionError:
        return _message_page(
            request,
            "Access Denied",
            "Administrator access is required.",
            HTTPStatus.FORBIDDEN,
        )

    messages.success(request, f"{GEOGRAPHY_LEVELS[level]} '{deleted_name}' deleted.")
    return redirect(f"/geography?level={level}")


@role_required("Administrator")
@require_GET
def precinct_list(request: HttpRequest) -> HttpResponse:
    """Redirect legacy /precincts route to the Precincts tab in /geography."""
    return redirect("/geography?level=precinct")


@role_required("Administrator")
@require_http_methods(["GET", "POST"])
def precinct_new(request: HttpRequest) -> HttpResponse:
    """Create a precinct together with its polling location and office profile."""
    cities = city_choices()
    if request.method == "GET":
        raw_city = (request.GET.get("city_id") or "").strip()
        picked = parse_positive_int(raw_city) if raw_city else None
        if raw_city and (picked is None or picked not in {cid for cid, _ in cities}):
            return _message_page(
                request,
                "Invalid Request",
                "Select an existing city.",
                HTTPStatus.BAD_REQUEST,
            )
        return render(
            request,
            "admin/precinct-edit.html",
            {
                "cities": cities,
                "values": {"city_id": str(picked) if picked else ""},
                "errors": {},
            },
        )

    raw_city = request.POST.get("city_id") or request.POST.get("city") or ""
    values = {
        "city_id": raw_city,
        "precinct_name": request.POST.get("precinct_name", ""),
        **{field: request.POST.get(field, "") for field in PROFILE_FIELDS},
    }
    actor_id = _actor_id(request)
    try:
        with transaction.atomic():
            precinct = create_precinct(
                parse_positive_int(raw_city) or 0,
                values["precinct_name"],
                actor_user_id=actor_id,
            )
            save_precinct_profile(
                precinct.precinct_id,
                actor_user_id=actor_id,
                **{field: values[field] for field in PROFILE_FIELDS},
            )
    except GeographyError as exc:
        renamed = {"name": "precinct_name", "parent_id": "city_id"}
        mapped = {renamed.get(k, k): v for k, v in exc.errors.items()}
        return render(
            request,
            "admin/precinct-edit.html",
            {"cities": cities, "values": values, "errors": mapped},
            status=exc.status_code,
        )
    except PrecinctError as exc:
        return render(
            request,
            "admin/precinct-edit.html",
            {"cities": cities, "values": values, "errors": exc.errors},
            status=exc.status_code,
        )
    except PermissionError:
        return _message_page(
            request,
            "Access Denied",
            "Administrator access is required.",
            HTTPStatus.FORBIDDEN,
        )

    messages.success(request, "Precinct created.")
    return redirect(f"/precincts/manage?precinct_id={precinct.precinct_id}")


def _precinct_detail_context(
    precinct_id: int,
    *,
    values: dict[str, str] | None = None,
    errors: dict[str, str] | None = None,
    keep_profile_values: bool = False,
) -> dict[str, Any] | None:
    precinct = (
        Precinct.objects.select_related("city", "constituency")
        .filter(pk=precinct_id)
        .first()
    )
    if precinct is None:
        return None
    snapshot_started_elections()
    profile = PrecinctProfile.objects.filter(precinct_id=precinct_id).first()
    now = timezone.now()
    elections: list[tuple[Any, str]] = []
    for ep in (
        ElectionPrecinct.objects.select_related("election")
        .filter(precinct_id=precinct_id)
        .order_by("election__start_date")
    ):
        el = ep.election
        phase = (
            "Scheduled"
            if now < el.start_date
            else "Underway" if now < el.end_date else "Ended"
        )
        elections.append((el, phase))

    manager_choices = [
        (
            acc.user_id,
            f"{acc.name} (moves from another precinct)" if acc.precinct_id else acc.name,
        )
        for acc in Account.objects.filter(
            role="Poll Manager", account_status="Approved"
        )
        .exclude(precinct_id=precinct_id)
        .order_by("name", "user_id")
    ]
    profile_values = (
        {field: (values or {}).get(field, "") for field in PROFILE_FIELDS}
        if keep_profile_values and values is not None
        else {
            field: getattr(profile, field, "") if profile is not None else ""
            for field in PROFILE_FIELDS
        }
    )
    return {
        "precinct": precinct,
        "city_name": precinct.city.city_name,
        "constituency_name": (
            precinct.constituency.constituency_name if precinct.constituency else None
        ),
        "profile": profile,
        "profile_values": profile_values,
        "values": values or {},
        "coverage": zip_ranges_for_precinct(precinct_id),
        "managers": precinct_managers(precinct_id),
        "manager_choices": manager_choices,
        "voters": count_assigned_voters().get(precinct_id, 0),
        "elections": elections,
        "frozen": bool(elections_underway(precinct_id)),
        "errors": errors or {},
    }


@role_required("Administrator")
@require_GET
def precinct_manage(request: HttpRequest) -> HttpResponse:
    """Display precinct profile, ZIP+4 coverage, and Poll Manager assignment forms."""
    precinct_id = parse_positive_int(request.GET.get("precinct_id"))
    context = _precinct_detail_context(precinct_id) if precinct_id else None
    if context is None:
        return _message_page(
            request, "Not Found", "Precinct not found.", HTTPStatus.NOT_FOUND
        )
    return render(request, "admin/precinct-detail.html", context)


def _precinct_mutation(
    request: HttpRequest,
    action: Callable[[int, int], str],
    *,
    keep_profile_values: bool = False,
) -> HttpResponse:
    precinct_id = parse_positive_int(request.POST.get("precinct_id"))
    if precinct_id is None:
        return _message_page(
            request, "Not Found", "Precinct not found.", HTTPStatus.NOT_FOUND
        )
    values = {k: str(v) for k, v in request.POST.items()}
    try:
        notice = action(_actor_id(request), precinct_id)
    except PermissionError:
        return _message_page(
            request,
            "Access Denied",
            "Administrator access is required.",
            HTTPStatus.FORBIDDEN,
        )
    except PrecinctError as exc:
        if exc.status_code == HTTPStatus.NOT_FOUND and "precinct_id" in exc.errors:
            return _message_page(
                request, "Not Found", "Precinct not found.", HTTPStatus.NOT_FOUND
            )
        context = _precinct_detail_context(
            precinct_id,
            values=values,
            errors=exc.errors,
            keep_profile_values=keep_profile_values,
        )
        if context is None:
            return _message_page(
                request, "Not Found", "Precinct not found.", HTTPStatus.NOT_FOUND
            )
        return render(
            request,
            "admin/precinct-detail.html",
            context,
            status=exc.status_code,
        )
    messages.success(request, notice)
    return redirect(f"/precincts/manage?precinct_id={precinct_id}")


@role_required("Administrator")
@require_POST
def precinct_profile(request: HttpRequest) -> HttpResponse:
    """Save polling location and office contact details for a precinct."""

    def save(actor_id: int, precinct_id: int) -> str:
        changed = save_precinct_profile(
            precinct_id,
            actor_user_id=actor_id,
            **{field: request.POST.get(field, "") for field in PROFILE_FIELDS},
        )
        return (
            "Polling location and office contact saved."
            if changed
            else "No changes were needed."
        )

    return _precinct_mutation(request, save, keep_profile_values=True)


@role_required("Administrator")
@require_POST
def precinct_coverage_add(request: HttpRequest) -> HttpResponse:
    """Add ZIP+4 coverage to a precinct and reassign matching voters."""

    def add(actor_id: int, precinct_id: int) -> str:
        zip_range = parse_zip_range(
            request.POST.get("zip_start", ""), request.POST.get("zip_end", "")
        )
        added = add_zip_coverage(precinct_id, zip_range, actor_user_id=actor_id)
        return (
            "ZIP+4 coverage added and voters reassigned."
            if added
            else "No changes were needed."
        )

    return _precinct_mutation(request, add)


@role_required("Administrator")
@require_POST
def precinct_coverage_remove(request: HttpRequest) -> HttpResponse:
    """Remove ZIP+4 coverage from a precinct and unassign affected voters."""

    def remove(actor_id: int, precinct_id: int) -> str:
        zip_range = parse_zip_range(
            request.POST.get("zip_start", ""), request.POST.get("zip_end", "")
        )
        remove_zip_coverage(precinct_id, zip_range, actor_user_id=actor_id)
        return "ZIP+4 coverage removed; affected voters are now unassigned."

    return _precinct_mutation(request, remove)


@role_required("Administrator")
@require_POST
def precinct_manager_assign(request: HttpRequest) -> HttpResponse:
    """Assign an approved Poll Manager to manage a precinct."""

    def assign(actor_id: int, precinct_id: int) -> str:
        manager_id = parse_positive_int(request.POST.get("manager_id"))
        if manager_id is None:
            raise PrecinctError({"manager_id": "Select a Poll Manager"})
        changed = assign_precinct_manager(
            precinct_id, manager_id, actor_user_id=actor_id
        )
        return "Poll Manager assigned." if changed else "No changes were needed."

    return _precinct_mutation(request, assign)


@role_required("Administrator")
@require_POST
def precinct_manager_unassign(request: HttpRequest) -> HttpResponse:
    """Remove a Poll Manager assignment from a precinct."""

    def unassign(actor_id: int, precinct_id: int) -> str:
        manager_id = parse_positive_int(request.POST.get("manager_id"))
        if manager_id is None:
            raise PrecinctError({"manager_id": "Select a Poll Manager"})
        unassign_precinct_manager(precinct_id, manager_id, actor_user_id=actor_id)
        return "Poll Manager removed from this precinct."

    return _precinct_mutation(request, unassign)
