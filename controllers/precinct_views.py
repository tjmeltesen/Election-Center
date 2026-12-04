"""Render UC01 precinct pages from template fragments; values are escaped here."""

from __future__ import annotations

from collections.abc import Mapping
from html import escape
from http import HTTPStatus
from urllib.parse import urlencode

from controllers.base.navigation import account_navigation
from controllers.base.rendering import render_page, template
from controllers.base.response import Response
from models.precincts.links import ELECTED_BODY_SUGGESTIONS
from models.precincts.profile import PROFILE_FIELDS
from services.internal.precinctService import PrecinctDetail, PrecinctRow

CSRF_SCOPE = "/precincts"

PROFILE_LABELS = {
    "polling_location": "Polling location address",
    "office_name": "Office name",
    "office_phone": "Office phone",
    "office_email": "Office email",
    "office_mailing_address": "Office mailing address",
}
_PROFILE_ATTRIBUTES = {
    "polling_location": 'required autocomplete="off"',
    "office_name": 'required autocomplete="off"',
    "office_phone": 'required type="tel" inputmode="tel" autocomplete="off"',
    "office_email": 'required type="email" autocomplete="off"',
    "office_mailing_address": 'required autocomplete="off"',
}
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


def _head(title: str) -> str:
    return template("precincts/head.html").substitute(title=escape(title))


def field(
    name: str,
    label: str,
    value: str,
    errors: Mapping[str, str],
    *,
    maxlength: int = 255,
    attributes: str = 'autocomplete="off"',
) -> str:
    error = errors.get(name, "")
    return template("precincts/field.html").substitute(
        name=name,
        label=escape(label),
        value=escape(value),
        maxlength=maxlength,
        attributes=attributes,
        error=escape(error),
        invalid='aria-invalid="true"' if error else "",
    )


def options(
    choices: list[tuple[int, str]] | list[tuple[str, str]], selected: str
) -> str:
    option = template("precincts/option.html")
    return "".join(
        option.substitute(
            value=escape(str(value)),
            label=escape(label),
            selected=" selected" if str(value) == selected else "",
        )
        for value, label in choices
    )


def error_summary(errors: Mapping[str, str]) -> str:
    if not errors:
        return ""
    item = template("precincts/error_item.html")
    return template("precincts/error_summary.html").substitute(
        heading="Nothing was saved. Fix the following:",
        items="".join(item.substitute(message=escape(m)) for m in errors.values()),
    )


def profile_fields(values: Mapping[str, str], errors: Mapping[str, str]) -> str:
    return template("precincts/profile_fields.html").substitute(
        {
            name: field(
                name,
                PROFILE_LABELS[name],
                values.get(name, ""),
                errors,
                maxlength=50 if name == "office_phone" else 255,
                attributes=_PROFILE_ATTRIBUTES[name],
            )
            for name in PROFILE_FIELDS
        }
    )


def manage_url(precinct_id: int, notice: str = "") -> str:
    query = {"precinct_id": precinct_id}
    if notice:
        query["notice"] = notice  # type: ignore[assignment]
    return "/precincts/manage?" + urlencode(query)


def list_page(rows: list[PrecinctRow], unassigned: int, notice: str = "") -> Response:
    row = template("precincts/list_row.html")
    body = "".join(
        row.substitute(
            manage_url=escape(manage_url(item.precinct.precinct_id)),
            name=escape(item.precinct.precinct_name),
            city=escape(item.city_name),
            polling_location=escape(
                item.profile.polling_location if item.profile else "Not set"
            ),
            codes=item.covered_codes,
            voters=item.voters,
            managers=item.managers,
            status="Complete" if item.complete else "Needs details or coverage",
        )
        for item in rows
    ) or template("precincts/empty_row.html").substitute(
        columns=7, message="No precincts yet."
    )
    return render_page(
        "precincts/list.html",
        head=_head("Precinct Management"),
        navigation=account_navigation("precincts", "Administrator"),
        notice=escape(NOTICES.get(notice, "")),
        precinct_count=len(rows),
        unassigned=unassigned,
        rows=body,
    )


def new_page(
    csrf_token: str,
    cities: list[tuple[int, str]],
    values: Mapping[str, str] | None = None,
    errors: Mapping[str, str] | None = None,
    status: HTTPStatus = HTTPStatus.OK,
) -> Response:
    values = values or {}
    errors = errors or {}
    return render_page(
        "precincts/new.html",
        status=status,
        head=_head("Create a precinct"),
        navigation=account_navigation("precincts", "Administrator"),
        errors=error_summary(errors),
        csrf_token=escape(csrf_token),
        city_options=options(cities, values.get("city_id", "")),
        city_error=escape(errors.get("city_id", "")),
        city_invalid='aria-invalid="true"' if "city_id" in errors else "",
        name_field=field(
            "precinct_name",
            "Precinct name or identifier",
            values.get("precinct_name", ""),
            errors,
            attributes='required autocomplete="off"',
        ),
        profile_fields=profile_fields(values, errors),
    )


def _remove_item(
    label: str, action: str, hidden: str, fields: Mapping[str, str]
) -> str:
    hidden_field = template("precincts/hidden_field.html")
    return template("precincts/remove_item.html").substitute(
        label=escape(label),
        action=action,
        hidden=hidden,
        fields="".join(
            hidden_field.substitute(name=name, value=escape(value))
            for name, value in fields.items()
        ),
    )


def _none(message: str) -> str:
    return template("precincts/none_item.html").substitute(message=escape(message))


def manage_page(
    detail: PrecinctDetail,
    csrf_token: str,
    *,
    notice: str = "",
    values: Mapping[str, str] | None = None,
    errors: Mapping[str, str] | None = None,
    status: HTTPStatus = HTTPStatus.OK,
) -> Response:
    errors = errors or {}
    precinct_id = detail.precinct.precinct_id
    hidden = template("precincts/hidden.html").substitute(
        csrf_token=escape(csrf_token), precinct_id=precinct_id
    )
    profile_values = (
        dict(values)
        if values is not None
        else (
            {name: str(getattr(detail.profile, name)) for name in PROFILE_FIELDS}
            if detail.profile
            else {}
        )
    )
    submitted = values or {}
    ranges = "".join(
        _remove_item(
            str(zip_range),
            "/precincts/coverage/remove",
            hidden,
            {
                "zip_start": f"{zip_range.zip_code}-{zip_range.first}",
                "zip_end": zip_range.last,
            },
        )
        for zip_range in detail.coverage
    ) or _none("No ZIP+4 codes yet. Voters can't be assigned until coverage exists.")
    links = "".join(
        _remove_item(
            f"{link.elected_body}: {name}",
            "/precincts/constituency/unlink",
            hidden,
            {"elected_body": link.elected_body},
        )
        for link, name in detail.links
    ) or _none("No constituency links yet.")
    managers = "".join(
        _remove_item(
            name,
            "/precincts/manager/unassign",
            hidden,
            {"manager_id": str(user_id)},
        )
        for user_id, name in detail.managers
    ) or _none("No Poll Managers assigned.")
    elections = (
        "; ".join(f"{election.name} ({phase})" for election, phase in detail.elections)
        or "None"
    )
    return render_page(
        "precincts/manage.html",
        status=status,
        head=_head(detail.precinct.precinct_name),
        navigation=account_navigation("precincts", "Administrator"),
        name=escape(detail.precinct.precinct_name),
        city=escape(detail.city_name),
        notice=escape(NOTICES.get(notice, "")),
        errors=error_summary(errors),
        frozen=template("precincts/frozen.html").template if detail.frozen else "",
        voters=detail.voters,
        code_count=sum(zip_range.size for zip_range in detail.coverage),
        manager_count=len(detail.managers),
        elections=escape(elections),
        delete_url=escape(
            "/geography/delete?"
            + urlencode({"level": "precinct", "unit_id": precinct_id})
        ),
        hidden=hidden,
        profile_fields=profile_fields(profile_values, errors),
        ranges=ranges,
        zip_start_field=field(
            "zip_start",
            "ZIP+4 (or range start)",
            submitted.get("zip_start", ""),
            errors,
            maxlength=10,
            attributes='required inputmode="numeric" placeholder="52242-0001"',
        ),
        zip_end_field=field(
            "zip_end",
            "Range end (optional)",
            submitted.get("zip_end", ""),
            errors,
            maxlength=10,
            attributes='inputmode="numeric" placeholder="0100"',
        ),
        links=links,
        body_field=field(
            "elected_body",
            "Elected body",
            submitted.get("elected_body", ""),
            errors,
            maxlength=100,
            attributes='required list="elected-bodies" autocomplete="off"',
        ),
        body_options="".join(
            template("precincts/option.html").substitute(
                value=escape(body), label=escape(body), selected=""
            )
            for body in ELECTED_BODY_SUGGESTIONS
        ),
        constituency_options=options(
            detail.constituency_choices, submitted.get("constituency_id", "")
        ),
        constituency_error=escape(errors.get("constituency_id", "")),
        managers=managers,
        manager_options=options(
            detail.manager_choices, submitted.get("manager_id", "")
        ),
        manager_error=escape(errors.get("manager_id", "")),
    )
