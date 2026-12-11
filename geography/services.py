"""Geographic hierarchy, precinct profile, ZIP+4 coverage, and assignment services."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any

from django.apps import apps
from django.db import IntegrityError, models, transaction
from django.db.models import Count
from django.db.models.deletion import ProtectedError
from django.utils import timezone

from auditing.models import SYSTEM_ACTOR_ID, AuditAction, AuditEvent
from common.validators import (
    EMAIL_RE,
    PHONE_10_RE,
    POSITIVE_INT_MAX,
    has_control_chars,
    normalize_email,
    normalize_phone,
    normalize_whitespace,
    parse_positive_int,
)
from geography.models import (
    City,
    County,
    ElectoralConstituency,
    Precinct,
    PrecinctProfile,
    PrecinctZipCoverage,
    State,
)

MAX_RANGE = 10_000
NAME_LIMIT = 255
_UNSET: Any = object()

_ZIP_PLUS4_RE = re.compile(r"^(\d{5})-?(\d{4})$")
_PLUS4_RE = re.compile(r"^\d{4}$")
_PHONE_TEXT_RE = re.compile(r"^[0-9()+.\s-]+$")

GEOGRAPHY_LEVELS: dict[str, str] = {
    "state": "State",
    "county": "County",
    "city": "City",
    "precinct": "Precinct",
    "constituency": "Electoral Constituency",
}

GEOGRAPHY_PARENTS: dict[str, str] = {
    "county": "state",
    "city": "county",
    "precinct": "city",
    "constituency": "city",
}

PROFILE_FIELDS: tuple[str, ...] = (
    "polling_location",
    "office_name",
    "office_phone",
    "office_email",
    "office_mailing_address",
)


class GeographyError(Exception):
    """Field-level validation or conflict error for geographic operations."""

    def __init__(
        self, errors: dict[str, str], status_code: int = HTTPStatus.BAD_REQUEST
    ) -> None:
        super().__init__("; ".join(errors.values()))
        self.errors = errors
        self.status_code = int(status_code)


class PrecinctError(Exception):
    """Field-level validation or conflict error for precinct management."""

    def __init__(
        self, errors: dict[str, str], status_code: int = HTTPStatus.BAD_REQUEST
    ) -> None:
        super().__init__("; ".join(errors.values()))
        self.errors = errors
        self.status_code = int(status_code)


@dataclass(frozen=True)
class DependencyCount:
    """Count of dependent records blocking deletion or shown as context."""

    singular: str
    plural: str
    total: int

    def text(self) -> str:
        return f"{self.total} {self.singular if self.total == 1 else self.plural}"


@dataclass(frozen=True)
class ZipRange:
    """Inclusive run of ZIP+4 add-on codes inside a single five-digit ZIP."""

    zip_code: str
    first: str
    last: str

    @property
    def size(self) -> int:
        return int(self.last) - int(self.first) + 1

    def codes(self) -> list[str]:
        return [f"{code:04d}" for code in range(int(self.first), int(self.last) + 1)]

    def __str__(self) -> str:
        start = f"{self.zip_code}-{self.first}"
        return start if self.first == self.last else f"{start} to {self.last}"


def _get_model(app_label: str, model_name: str) -> type[models.Model] | None:
    try:
        return apps.get_model(app_label, model_name)
    except LookupError:
        return None


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _account_role_filter(account_model: type[models.Model], role_name: str) -> dict[str, Any]:
    role_field = account_model._meta.get_field("role")
    if role_field.is_relation:
        return {"role__role_name": role_name}
    return {"role": role_name}


def _account_role_name(account: Any) -> str:
    role = getattr(account, "role", None)
    if isinstance(role, str):
        return role
    return str(getattr(role, "role_name", "") or "")


def _validate_unit_name(raw: str | None, level: str) -> tuple[str, dict[str, str]]:
    label = GEOGRAPHY_LEVELS[level]
    name = normalize_whitespace(raw)
    if not name:
        return "", {"name": f"{label} name is required"}
    if len(name) > NAME_LIMIT:
        return name, {"name": f"{label} name must be at most {NAME_LIMIT} characters"}
    if has_control_chars(name):
        return name, {"name": f"{label} name contains characters that are not allowed"}
    return name, {}


def _validate_state_code(raw: str | None) -> tuple[str, dict[str, str]]:
    code = (raw or "").strip()
    if len(code) != 2 or not code.isascii() or not code.isalpha():
        return code.upper(), {"code": "Enter a two-letter state code, like IA"}
    return code.upper(), {}


def _validate_positive_id(value: int | str | None, field: str, message: str) -> int:
    parsed = parse_positive_int(value)
    if parsed is None:
        raise GeographyError({field: message})
    return parsed


def require_administrator(actor_user_id: int) -> None:
    """Recheck an Approved Administrator account with a row lock."""
    if type(actor_user_id) is not int or not 0 < actor_user_id <= POSITIVE_INT_MAX:
        raise PermissionError("An approved Administrator session is required")
    account_model = _get_model("accounts", "Account")
    if account_model is None:
        raise PermissionError("An approved Administrator session is required")
    account = (
        account_model.objects.select_for_update()
        .filter(
            pk=actor_user_id,
            account_status="Approved",
            must_change_password=False,
            **_account_role_filter(account_model, "Administrator"),
        )
        .first()
    )
    if account is None:
        raise PermissionError("An approved Administrator session is required")


def lock_precinct(precinct_id: int) -> Precinct:
    """Lock and return a precinct, or raise PrecinctError."""
    if type(precinct_id) is not int or not 0 < precinct_id <= POSITIVE_INT_MAX:
        raise PrecinctError({"precinct_id": "Select an existing precinct"})
    precinct = Precinct.objects.select_for_update().filter(pk=precinct_id).first()
    if precinct is None:
        raise PrecinctError(
            {"precinct_id": "This precinct no longer exists"}, HTTPStatus.NOT_FOUND
        )
    return precinct


def _lock_participating_elections(precinct_id: int) -> list[Any]:
    ep_model = _get_model("elections", "ElectionPrecinct")
    election_model = _get_model("elections", "Election")
    if ep_model is None or election_model is None:
        return []
    election_ids = list(
        ep_model.objects.filter(precinct_id=precinct_id)
        .order_by("election_id")
        .values_list("election_id", flat=True)
    )
    if not election_ids:
        return []
    elections = list(
        election_model.objects.select_for_update()
        .filter(pk__in=election_ids)
        .order_by("pk")
    )
    current_ids = list(
        ep_model.objects.select_for_update()
        .filter(precinct_id=precinct_id)
        .order_by("election_id")
        .values_list("election_id", flat=True)
    )
    if current_ids != election_ids:
        raise GeographyError(
            {"save": "Election participation changed. Reload the form and try again."},
            HTTPStatus.CONFLICT,
        )
    return elections


def elections_underway(precinct_id: int) -> list[Any]:
    """Return participating elections where start_date <= now < end_date."""
    ep_model = _get_model("elections", "ElectionPrecinct")
    election_model = _get_model("elections", "Election")
    if ep_model is None or election_model is None:
        return []
    now = timezone.now()
    election_ids = list(
        ep_model.objects.filter(precinct_id=precinct_id).values_list(
            "election_id", flat=True
        )
    )
    if not election_ids:
        return []
    return [
        election
        for election in election_model.objects.filter(pk__in=election_ids).order_by("pk")
        if _as_utc(election.start_date) <= now < _as_utc(election.end_date)
    ]


def require_unfrozen(precinct_id: int) -> None:
    """Reject coverage or constituency changes during a started election."""
    underway = elections_underway(precinct_id)
    if underway:
        names = ", ".join(str(election.name) for election in underway)
        raise PrecinctError(
            {
                "save": (
                    "This precinct participates in an election that has started "
                    f"({names}); its ZIP+4 coverage and constituency assignments "
                    "cannot change until the election ends"
                )
            },
            HTTPStatus.CONFLICT,
        )


def _retained_ballot_exists(election_id: int, precinct_id: int) -> bool:
    ballot_model = _get_model("elections", "Ballot")
    if ballot_model is None:
        return False
    return (
        ballot_model.objects.select_for_update()
        .filter(election_id=election_id, precinct_id=precinct_id)
        .exists()
    )


def require_unused_for_parent_change(level: str, unit: models.Model) -> None:
    """Reject parent moves when any incoming foreign key references the unit."""
    relations = sorted(
        unit._meta.related_objects,
        key=lambda rel: (rel.related_model._meta.db_table, rel.field.name),
    )
    for rel in relations:
        related_model = rel.related_model
        if related_model.objects.select_for_update().filter(
            **{rel.field.name: unit.pk}
        ).exists():
            table_label = related_model._meta.db_table.replace("_", " ")
            raise GeographyError(
                {
                    "parent_id": (
                        f"This {level} is in use by {table_label} records "
                        "and cannot be moved."
                    )
                },
                HTTPStatus.CONFLICT,
            )


def count_dependencies(level: str, unit_id: int) -> list[DependencyCount]:
    """Count references to a geographic unit across blocking dependent tables."""
    if level not in GEOGRAPHY_LEVELS:
        raise ValueError("Unsupported geographic level")
    checks: list[tuple[str, str, type[models.Model] | None, dict[str, Any]]] = []
    if level == "state":
        checks = [("county", "counties", County, {"state_id": unit_id})]
    elif level == "county":
        checks = [("city", "cities", City, {"county_id": unit_id})]
    elif level == "city":
        checks = [
            ("precinct", "precincts", Precinct, {"city_id": unit_id}),
            (
                "electoral constituency",
                "electoral constituencies",
                ElectoralConstituency,
                {"city_id": unit_id},
            ),
            (
                "voter address",
                "voter addresses",
                _get_model("accounts", "Address"),
                {"city_id": unit_id},
            ),
        ]
    elif level == "precinct":
        checks = [
            ("voter", "voters", _get_model("accounts", "Account"), {"precinct_id": unit_id}),
            (
                "election",
                "elections",
                _get_model("elections", "ElectionPrecinct"),
                {"precinct_id": unit_id},
            ),
            ("ballot", "ballots", _get_model("elections", "Ballot"), {"precinct_id": unit_id}),
        ]
    elif level == "constituency":
        checks = [
            ("precinct", "precincts", Precinct, {"constituency_id": unit_id}),
            ("race", "races", _get_model("elections", "Race"), {"constituency_id": unit_id}),
        ]

    counts: list[DependencyCount] = []
    for singular, plural, model, filters in checks:
        if model is None:
            continue
        total = model.objects.filter(**filters).count()
        if total > 0:
            counts.append(DependencyCount(singular, plural, total))
    return counts


def _join_counts(counts: list[DependencyCount]) -> str:
    texts = [count.text() for count in counts]
    if len(texts) == 1:
        return texts[0]
    return ", ".join(texts[:-1]) + f" and {texts[-1]}"


def dependency_note(level: str, unit_id: int) -> str:
    noun = GEOGRAPHY_LEVELS[level].lower()
    counts = count_dependencies(level, unit_id)
    if not counts:
        return f"Nothing else depends on this {noun}."
    return f"This {noun} is in use by {_join_counts(counts)}."


def delete_blocker(level: str, unit_id: int) -> str | None:
    counts = count_dependencies(level, unit_id)
    if not counts:
        return None
    noun = GEOGRAPHY_LEVELS[level].lower()
    return (
        f"This {noun} can't be deleted because it is in use by "
        f"{_join_counts(counts)}. Remove or reassign them first."
    )


def count_assigned_voters() -> dict[int, int]:
    """Count assigned Voter accounts per precinct, excluding managers and admins."""
    account_model = _get_model("accounts", "Account")
    if account_model is None:
        return {}
    rows = (
        account_model.objects.filter(
            precinct_id__isnull=False,
            **_account_role_filter(account_model, "Voter"),
        )
        .values("precinct_id")
        .annotate(total=Count("pk"))
    )
    return {row["precinct_id"]: row["total"] for row in rows}


def count_assignments(level: str) -> dict[str, dict[int, int]]:
    """Count child units and constituency/voter assignments per parent ID."""
    if level not in GEOGRAPHY_LEVELS:
        raise ValueError("Unsupported geographic level")
    if level == "state":
        return {
            "counties": dict(
                County.objects.values("state_id")
                .annotate(total=Count("pk"))
                .values_list("state_id", "total")
            )
        }
    if level == "county":
        return {
            "cities": dict(
                City.objects.values("county_id")
                .annotate(total=Count("pk"))
                .values_list("county_id", "total")
            )
        }
    if level == "city":
        return {
            "precincts": dict(
                Precinct.objects.values("city_id")
                .annotate(total=Count("pk"))
                .values_list("city_id", "total")
            ),
            "constituencies": dict(
                ElectoralConstituency.objects.values("city_id")
                .annotate(total=Count("pk"))
                .values_list("city_id", "total")
            ),
        }
    if level == "precinct":
        return {
            "voters": count_assigned_voters(),
            "constituencies": dict(
                Precinct.objects.filter(constituency_id__isnull=False)
                .values("precinct_id")
                .annotate(total=Count("pk"))
                .values_list("precinct_id", "total")
            ),
        }
    return {
        "precincts": dict(
            Precinct.objects.filter(constituency_id__isnull=False)
            .values("constituency_id")
            .annotate(total=Count("pk"))
            .values_list("constituency_id", "total")
        )
    }


def warnings_by_unit(level: str) -> dict[int, list[str]]:
    """Detect setup/coverage warnings per unit ID for a geographic level."""
    if level not in GEOGRAPHY_LEVELS:
        raise ValueError("Unsupported geographic level")
    counts = count_assignments(level)
    warnings: dict[int, list[str]] = {}
    if level == "state":
        for state_id in State.objects.values_list("state_id", flat=True):
            if counts["counties"].get(state_id, 0) == 0:
                warnings[state_id] = ["No counties"]
    elif level == "county":
        for county_id in County.objects.values_list("county_id", flat=True):
            if counts["cities"].get(county_id, 0) == 0:
                warnings[county_id] = ["No cities"]
    elif level == "city":
        for city_id in City.objects.values_list("city_id", flat=True):
            items: list[str] = []
            if counts["precincts"].get(city_id, 0) == 0:
                items.append("No precincts")
            if counts["constituencies"].get(city_id, 0) == 0:
                items.append("No constituencies")
            if items:
                warnings[city_id] = items
    elif level == "constituency":
        for constituency_id in ElectoralConstituency.objects.values_list(
            "constituency_id", flat=True
        ):
            if counts["precincts"].get(constituency_id, 0) == 0:
                warnings[constituency_id] = ["No precincts"]
    else:
        coverage = dict(
            PrecinctZipCoverage.objects.values("precinct_id")
            .annotate(total=Count("pk"))
            .values_list("precinct_id", "total")
        )
        manager_precincts: set[int] = set()
        account_model = _get_model("accounts", "Account")
        if account_model is not None:
            manager_precincts = set(
                account_model.objects.filter(
                    precinct_id__isnull=False,
                    **_account_role_filter(account_model, "Poll Manager"),
                ).values_list("precinct_id", flat=True)
            )
        for precinct_id, constituency_id in Precinct.objects.values_list(
            "precinct_id", "constituency_id"
        ):
            items = []
            if constituency_id is None:
                items.append("No constituency")
            if coverage.get(precinct_id, 0) == 0:
                items.append("No ZIP+4 coverage")
            if precinct_id not in manager_precincts:
                items.append("No Poll Manager assigned")
            if items:
                warnings[precinct_id] = items
    return warnings


def unit_warnings(level: str, unit_id: int) -> list[str]:
    """Return warning messages for a single geographic unit."""
    return warnings_by_unit(level).get(unit_id, [])


# ---------------------------------------------------------------------------
# Read & choice helpers
# ---------------------------------------------------------------------------


def list_states() -> list[State]:
    return list(State.objects.all())


def get_state(state_id: int) -> State | None:
    return State.objects.filter(pk=state_id).first()


def list_counties(state_id: int | None = None) -> list[County]:
    qs = County.objects.all()
    if state_id is not None:
        qs = qs.filter(state_id=state_id)
    return list(qs)


def get_county(county_id: int) -> County | None:
    return County.objects.filter(pk=county_id).first()


def list_cities(county_id: int | None = None) -> list[City]:
    qs = City.objects.all()
    if county_id is not None:
        qs = qs.filter(county_id=county_id)
    return list(qs)


def get_city(city_id: int) -> City | None:
    return City.objects.filter(pk=city_id).first()


def list_constituencies(city_id: int | None = None) -> list[ElectoralConstituency]:
    qs = ElectoralConstituency.objects.all()
    if city_id is not None:
        qs = qs.filter(city_id=city_id)
    return list(qs)


def get_constituency(constituency_id: int) -> ElectoralConstituency | None:
    return ElectoralConstituency.objects.filter(pk=constituency_id).first()


def list_precincts(city_id: int | None = None) -> list[Precinct]:
    qs = Precinct.objects.all()
    if city_id is not None:
        qs = qs.filter(city_id=city_id)
    return list(qs)


def get_precinct(precinct_id: int) -> Precinct | None:
    return Precinct.objects.filter(pk=precinct_id).first()


def state_choices() -> list[tuple[int, str]]:
    return [(s.state_id, f"{s.state_name} ({s.state_code})") for s in State.objects.all()]


def county_choices() -> list[tuple[int, str]]:
    return [
        (c.county_id, f"{c.county_name}, {c.state.state_code}")
        for c in County.objects.select_related("state").all()
    ]


def city_choices() -> list[tuple[int, str]]:
    return [
        (c.city_id, f"{c.city_name} ({c.county.county_name}, {c.county.state.state_code})")
        for c in City.objects.select_related("county__state").all()
    ]


def constituency_choices(precinct_id: int) -> list[tuple[int, str]]:
    precinct = get_precinct(precinct_id)
    if precinct is None:
        return []
    return [
        (c.constituency_id, c.constituency_name)
        for c in ElectoralConstituency.objects.filter(city_id=precinct.city_id)
    ]


def precinct_choices() -> list[tuple[int, str]]:
    return sorted(
        (
            (p.precinct_id, f"{p.precinct_name} ({p.city.city_name})")
            for p in Precinct.objects.select_related("city").all()
        ),
        key=lambda item: (item[1], item[0]),
    )


def parent_choices(level: str) -> list[tuple[int, str]]:
    if level == "county":
        return state_choices()
    if level == "city":
        return county_choices()
    if level in ("precinct", "constituency"):
        return city_choices()
    return []


# ---------------------------------------------------------------------------
# Geographic CRUD
# ---------------------------------------------------------------------------


def create_state(
    state_code: str, state_name: str, *, actor_user_id: int
) -> State:
    code, code_err = _validate_state_code(state_code)
    name, name_err = _validate_unit_name(state_name, "state")
    errors = {**code_err, **name_err}
    duplicate = False
    if "code" not in errors and State.objects.filter(state_code=code).exists():
        errors["code"] = "A state with this code already exists"
        duplicate = True
    if "name" not in errors and State.objects.filter(state_name=name).exists():
        errors["name"] = "A state with this name already exists"
        duplicate = True
    if errors:
        raise GeographyError(
            errors, HTTPStatus.CONFLICT if duplicate else HTTPStatus.BAD_REQUEST
        )
    try:
        with transaction.atomic():
            require_administrator(actor_user_id)
            state = State.objects.create(state_code=code, state_name=name)
            AuditEvent.log(
                action=AuditAction.GEOGRAPHY_CREATED,
                actor_user_id=actor_user_id,
                table_name="state",
                row_id=state.state_id,
                summary=f"code={state.state_code}; name={state.state_name}",
            )
    except IntegrityError:
        raise GeographyError(
            {"save": "A state with this code or name already exists"},
            HTTPStatus.CONFLICT,
        ) from None
    return state


def update_state(
    state_id: int,
    *,
    state_code: str | None = None,
    state_name: str | None = None,
    actor_user_id: int,
) -> tuple[State, bool]:
    _validate_positive_id(state_id, "save", "Select an existing state")
    errors: dict[str, str] = {}
    code: str | None = None
    name: str | None = None
    if state_code is not None:
        code, code_err = _validate_state_code(state_code)
        errors.update(code_err)
    if state_name is not None:
        name, name_err = _validate_unit_name(state_name, "state")
        errors.update(name_err)

    duplicate = False
    if code is not None and "code" not in errors:
        if State.objects.filter(state_code=code).exclude(pk=state_id).exists():
            errors["code"] = "A state with this code already exists"
            duplicate = True
    if name is not None and "name" not in errors:
        if State.objects.filter(state_name=name).exclude(pk=state_id).exists():
            errors["name"] = "A state with this name already exists"
            duplicate = True
    if errors:
        raise GeographyError(
            errors, HTTPStatus.CONFLICT if duplicate else HTTPStatus.BAD_REQUEST
        )

    try:
        with transaction.atomic():
            require_administrator(actor_user_id)
            state = State.objects.select_for_update().filter(pk=state_id).first()
            if state is None:
                raise GeographyError(
                    {"save": "This state no longer exists"}, HTTPStatus.NOT_FOUND
                )
            changes: list[str] = []
            update_fields: list[str] = []
            if code is not None and state.state_code != code:
                changes.append(f"code: {state.state_code} -> {code}")
                state.state_code = code
                update_fields.append("state_code")
            if name is not None and state.state_name != name:
                changes.append(f"name: {state.state_name} -> {name}")
                state.state_name = name
                update_fields.append("state_name")
            if not update_fields:
                return state, False
            state.save(update_fields=update_fields)
            AuditEvent.log(
                action=AuditAction.GEOGRAPHY_UPDATED,
                actor_user_id=actor_user_id,
                table_name="state",
                row_id=state.state_id,
                summary="; ".join(changes),
            )
    except IntegrityError:
        raise GeographyError(
            {"save": "A state with this code or name already exists"},
            HTTPStatus.CONFLICT,
        ) from None
    return state, True


def delete_state(state_id: int, *, actor_user_id: int) -> str:
    return _delete_unit("state", State, state_id, actor_user_id=actor_user_id)


def create_county(
    state_id: int, county_name: str, *, actor_user_id: int
) -> County:
    name, errors = _validate_unit_name(county_name, "county")
    sid = parse_positive_int(state_id)
    if sid is None:
        errors["parent_id"] = "Select a state"
    duplicate = False
    if "parent_id" not in errors:
        if not State.objects.filter(pk=sid).exists():
            errors["parent_id"] = "Select an existing state"
        elif "name" not in errors and County.objects.filter(
            state_id=sid, county_name=name
        ).exists():
            errors["name"] = "A county with this name already exists in this state"
            duplicate = True
    if errors:
        raise GeographyError(
            errors, HTTPStatus.CONFLICT if duplicate else HTTPStatus.BAD_REQUEST
        )
    try:
        with transaction.atomic():
            require_administrator(actor_user_id)
            county = County.objects.create(state_id=sid, county_name=name)
            AuditEvent.log(
                action=AuditAction.GEOGRAPHY_CREATED,
                actor_user_id=actor_user_id,
                table_name="county",
                row_id=county.county_id,
                summary=f"state_id={county.state_id}; name={county.county_name}",
            )
    except IntegrityError:
        raise GeographyError(
            {"name": "A county with this name already exists in this state"},
            HTTPStatus.CONFLICT,
        ) from None
    return county


def update_county(
    county_id: int,
    *,
    state_id: int | None = None,
    county_name: str | None = None,
    actor_user_id: int,
) -> tuple[County, bool]:
    _validate_positive_id(county_id, "save", "Select an existing county")
    errors: dict[str, str] = {}
    name: str | None = None
    if county_name is not None:
        name, name_err = _validate_unit_name(county_name, "county")
        errors.update(name_err)
    sid: int | None = None
    if state_id is not None:
        sid = parse_positive_int(state_id)
        if sid is None:
            errors["parent_id"] = "Select a state"
        elif not State.objects.filter(pk=sid).exists():
            errors["parent_id"] = "Select an existing state"
    if errors:
        raise GeographyError(errors)

    try:
        with transaction.atomic():
            require_administrator(actor_user_id)
            county = County.objects.select_for_update().filter(pk=county_id).first()
            if county is None:
                raise GeographyError(
                    {"save": "This county no longer exists"}, HTTPStatus.NOT_FOUND
                )
            target_state_id = sid if sid is not None else county.state_id
            target_name = name if name is not None else county.county_name
            if (
                County.objects.filter(state_id=target_state_id, county_name=target_name)
                .exclude(pk=county_id)
                .exists()
            ):
                raise GeographyError(
                    {"name": "A county with this name already exists in this state"},
                    HTTPStatus.CONFLICT,
                )
            changes: list[str] = []
            update_fields: list[str] = []
            if target_state_id != county.state_id:
                require_unused_for_parent_change("county", county)
                changes.append(f"state: {county.state_id} -> {target_state_id}")
                county.state_id = target_state_id
                update_fields.append("state")
            if target_name != county.county_name:
                changes.append(f"name: {county.county_name} -> {target_name}")
                county.county_name = target_name
                update_fields.append("county_name")
            if not update_fields:
                return county, False
            county.save(update_fields=update_fields)
            AuditEvent.log(
                action=AuditAction.GEOGRAPHY_UPDATED,
                actor_user_id=actor_user_id,
                table_name="county",
                row_id=county.county_id,
                summary="; ".join(changes),
            )
    except IntegrityError:
        raise GeographyError(
            {"name": "A county with this name already exists in this state"},
            HTTPStatus.CONFLICT,
        ) from None
    return county, True


def delete_county(county_id: int, *, actor_user_id: int) -> str:
    return _delete_unit("county", County, county_id, actor_user_id=actor_user_id)


def create_city(county_id: int, city_name: str, *, actor_user_id: int) -> City:
    name, errors = _validate_unit_name(city_name, "city")
    cid = parse_positive_int(county_id)
    if cid is None:
        errors["parent_id"] = "Select a county"
    duplicate = False
    if "parent_id" not in errors:
        if not County.objects.filter(pk=cid).exists():
            errors["parent_id"] = "Select an existing county"
        elif "name" not in errors and City.objects.filter(
            county_id=cid, city_name=name
        ).exists():
            errors["name"] = "A city with this name already exists in this county"
            duplicate = True
    if errors:
        raise GeographyError(
            errors, HTTPStatus.CONFLICT if duplicate else HTTPStatus.BAD_REQUEST
        )
    try:
        with transaction.atomic():
            require_administrator(actor_user_id)
            city = City.objects.create(county_id=cid, city_name=name)
            AuditEvent.log(
                action=AuditAction.GEOGRAPHY_CREATED,
                actor_user_id=actor_user_id,
                table_name="city",
                row_id=city.city_id,
                summary=f"county_id={city.county_id}; name={city.city_name}",
            )
    except IntegrityError:
        raise GeographyError(
            {"name": "A city with this name already exists in this county"},
            HTTPStatus.CONFLICT,
        ) from None
    return city


def update_city(
    city_id: int,
    *,
    county_id: int | None = None,
    city_name: str | None = None,
    actor_user_id: int,
) -> tuple[City, bool]:
    _validate_positive_id(city_id, "save", "Select an existing city")
    errors: dict[str, str] = {}
    name: str | None = None
    if city_name is not None:
        name, name_err = _validate_unit_name(city_name, "city")
        errors.update(name_err)
    cid: int | None = None
    if county_id is not None:
        cid = parse_positive_int(county_id)
        if cid is None:
            errors["parent_id"] = "Select a county"
        elif not County.objects.filter(pk=cid).exists():
            errors["parent_id"] = "Select an existing county"
    if errors:
        raise GeographyError(errors)

    try:
        with transaction.atomic():
            require_administrator(actor_user_id)
            city = City.objects.select_for_update().filter(pk=city_id).first()
            if city is None:
                raise GeographyError(
                    {"save": "This city no longer exists"}, HTTPStatus.NOT_FOUND
                )
            target_county_id = cid if cid is not None else city.county_id
            target_name = name if name is not None else city.city_name
            if (
                City.objects.filter(county_id=target_county_id, city_name=target_name)
                .exclude(pk=city_id)
                .exists()
            ):
                raise GeographyError(
                    {"name": "A city with this name already exists in this county"},
                    HTTPStatus.CONFLICT,
                )
            changes: list[str] = []
            update_fields: list[str] = []
            if target_county_id != city.county_id:
                require_unused_for_parent_change("city", city)
                changes.append(f"county: {city.county_id} -> {target_county_id}")
                city.county_id = target_county_id
                update_fields.append("county")
            if target_name != city.city_name:
                changes.append(f"name: {city.city_name} -> {target_name}")
                city.city_name = target_name
                update_fields.append("city_name")
            if not update_fields:
                return city, False
            city.save(update_fields=update_fields)
            AuditEvent.log(
                action=AuditAction.GEOGRAPHY_UPDATED,
                actor_user_id=actor_user_id,
                table_name="city",
                row_id=city.city_id,
                summary="; ".join(changes),
            )
    except IntegrityError:
        raise GeographyError(
            {"name": "A city with this name already exists in this county"},
            HTTPStatus.CONFLICT,
        ) from None
    return city, True


def delete_city(city_id: int, *, actor_user_id: int) -> str:
    return _delete_unit("city", City, city_id, actor_user_id=actor_user_id)


def create_constituency(
    city_id: int, constituency_name: str, *, actor_user_id: int
) -> ElectoralConstituency:
    name, errors = _validate_unit_name(constituency_name, "constituency")
    cid = parse_positive_int(city_id)
    if cid is None:
        errors["parent_id"] = "Select a city"
    duplicate = False
    if "parent_id" not in errors:
        if not City.objects.filter(pk=cid).exists():
            errors["parent_id"] = "Select an existing city"
        elif (
            "name" not in errors
            and ElectoralConstituency.objects.filter(
                city_id=cid, constituency_name=name
            ).exists()
        ):
            errors["name"] = (
                "A constituency with this name already exists in this city"
            )
            duplicate = True
    if errors:
        raise GeographyError(
            errors, HTTPStatus.CONFLICT if duplicate else HTTPStatus.BAD_REQUEST
        )
    try:
        with transaction.atomic():
            require_administrator(actor_user_id)
            constituency = ElectoralConstituency.objects.create(
                city_id=cid, constituency_name=name
            )
            AuditEvent.log(
                action=AuditAction.GEOGRAPHY_CREATED,
                actor_user_id=actor_user_id,
                table_name="electoral_constituency",
                row_id=constituency.constituency_id,
                summary=f"city_id={constituency.city_id}; name={constituency.constituency_name}",
            )
    except IntegrityError:
        raise GeographyError(
            {"name": "A constituency with this name already exists in this city"},
            HTTPStatus.CONFLICT,
        ) from None
    return constituency


def update_constituency(
    constituency_id: int,
    *,
    city_id: int | None = None,
    constituency_name: str | None = None,
    actor_user_id: int,
) -> tuple[ElectoralConstituency, bool]:
    _validate_positive_id(
        constituency_id, "save", "Select an existing electoral constituency"
    )
    errors: dict[str, str] = {}
    name: str | None = None
    if constituency_name is not None:
        name, name_err = _validate_unit_name(constituency_name, "constituency")
        errors.update(name_err)
    cid: int | None = None
    if city_id is not None:
        cid = parse_positive_int(city_id)
        if cid is None:
            errors["parent_id"] = "Select a city"
        elif not City.objects.filter(pk=cid).exists():
            errors["parent_id"] = "Select an existing city"
    if errors:
        raise GeographyError(errors)

    try:
        with transaction.atomic():
            require_administrator(actor_user_id)
            constituency = (
                ElectoralConstituency.objects.select_for_update()
                .filter(pk=constituency_id)
                .first()
            )
            if constituency is None:
                raise GeographyError(
                    {"save": "This electoral constituency no longer exists"},
                    HTTPStatus.NOT_FOUND,
                )
            target_city_id = cid if cid is not None else constituency.city_id
            target_name = name if name is not None else constituency.constituency_name
            if (
                ElectoralConstituency.objects.filter(
                    city_id=target_city_id, constituency_name=target_name
                )
                .exclude(pk=constituency_id)
                .exists()
            ):
                raise GeographyError(
                    {
                        "name": "A constituency with this name already exists in this city"
                    },
                    HTTPStatus.CONFLICT,
                )
            changes: list[str] = []
            update_fields: list[str] = []
            if target_city_id != constituency.city_id:
                require_unused_for_parent_change("constituency", constituency)
                changes.append(f"city: {constituency.city_id} -> {target_city_id}")
                constituency.city_id = target_city_id
                update_fields.append("city")
            if target_name != constituency.constituency_name:
                changes.append(
                    f"name: {constituency.constituency_name} -> {target_name}"
                )
                constituency.constituency_name = target_name
                update_fields.append("constituency_name")
            if not update_fields:
                return constituency, False
            constituency.save(update_fields=update_fields)
            AuditEvent.log(
                action=AuditAction.GEOGRAPHY_UPDATED,
                actor_user_id=actor_user_id,
                table_name="electoral_constituency",
                row_id=constituency.constituency_id,
                summary="; ".join(changes),
            )
    except IntegrityError:
        raise GeographyError(
            {"name": "A constituency with this name already exists in this city"},
            HTTPStatus.CONFLICT,
        ) from None
    return constituency, True


def delete_constituency(constituency_id: int, *, actor_user_id: int) -> str:
    return _delete_unit(
        "constituency",
        ElectoralConstituency,
        constituency_id,
        actor_user_id=actor_user_id,
    )


def _check_same_city_constituency(
    constituency_id: int, city_id: int
) -> ElectoralConstituency:
    constituency = ElectoralConstituency.objects.filter(pk=constituency_id).first()
    if constituency is None:
        raise GeographyError(
            {
                "constituency_id": (
                    "That constituency no longer exists. "
                    "Reload the form and pick one from the list."
                )
            }
        )
    if constituency.city_id != city_id:
        there = City.objects.filter(pk=constituency.city_id).first()
        here = City.objects.filter(pk=city_id).first()
        raise GeographyError(
            {
                "constituency_id": (
                    f"{constituency.constituency_name} is in "
                    f"{there.city_name if there else 'another city'}, but this "
                    f"precinct is in {here.city_name if here else 'a different city'}. "
                    "A precinct can only be mapped to a constituency in its own city."
                )
            }
        )
    return constituency


def create_precinct(
    city_id: int,
    precinct_name: str,
    *,
    constituency_id: int | None = None,
    actor_user_id: int,
) -> Precinct:
    name, errors = _validate_unit_name(precinct_name, "precinct")
    cid = parse_positive_int(city_id)
    if cid is None:
        errors["parent_id"] = "Select a city"
    duplicate = False
    if "parent_id" not in errors:
        if not City.objects.filter(pk=cid).exists():
            errors["parent_id"] = "Select an existing city"
        elif "name" not in errors and Precinct.objects.filter(
            city_id=cid, precinct_name=name
        ).exists():
            errors["name"] = "A precinct with this name already exists in this city"
            duplicate = True
    const_id: int | None = None
    if constituency_id is not None:
        const_id = parse_positive_int(constituency_id)
        if const_id is None:
            errors["constituency_id"] = "Select a constituency from the list"
    if errors:
        raise GeographyError(
            errors, HTTPStatus.CONFLICT if duplicate else HTTPStatus.BAD_REQUEST
        )
    assert cid is not None
    if const_id is not None:
        _check_same_city_constituency(const_id, cid)
    try:
        with transaction.atomic():
            require_administrator(actor_user_id)
            precinct = Precinct(
                city_id=cid,
                precinct_name=name,
                constituency_id=const_id,
            )
            precinct.full_clean()
            precinct.save()
            AuditEvent.log(
                action=AuditAction.GEOGRAPHY_CREATED,
                actor_user_id=actor_user_id,
                table_name="precinct",
                row_id=precinct.precinct_id,
                summary=f"city_id={precinct.city_id}; name={precinct.precinct_name}",
            )
            if const_id is not None:
                AuditEvent.log(
                    action=AuditAction.PRECINCT_CONSTITUENCY_LINKED,
                    actor_user_id=actor_user_id,
                    table_name="precinct",
                    row_id=precinct.precinct_id,
                    summary=f"constituency_id: none -> {const_id}",
                )
    except IntegrityError:
        raise GeographyError(
            {"name": "A precinct with this name already exists in this city"},
            HTTPStatus.CONFLICT,
        ) from None
    return precinct


def update_precinct(
    precinct_id: int,
    *,
    city_id: int | None = None,
    precinct_name: str | None = None,
    constituency_id: int | None = _UNSET,
    actor_user_id: int,
) -> tuple[Precinct, bool]:
    _validate_positive_id(precinct_id, "save", "Select an existing precinct")
    errors: dict[str, str] = {}
    name: str | None = None
    if precinct_name is not None:
        name, name_err = _validate_unit_name(precinct_name, "precinct")
        errors.update(name_err)
    cid: int | None = None
    if city_id is not None:
        cid = parse_positive_int(city_id)
        if cid is None:
            errors["parent_id"] = "Select a city"
        elif not City.objects.filter(pk=cid).exists():
            errors["parent_id"] = "Select an existing city"

    parsed_const: int | None = None
    const_supplied = constituency_id is not _UNSET
    if const_supplied and constituency_id not in (None, ""):
        parsed_const = parse_positive_int(constituency_id)
        if parsed_const is None:
            errors["constituency_id"] = "Select a constituency from the list"
    if errors:
        raise GeographyError(errors)

    try:
        with transaction.atomic():
            require_administrator(actor_user_id)
            need_elections = name is not None or const_supplied
            elections = _lock_participating_elections(precinct_id) if need_elections else []
            precinct = Precinct.objects.select_for_update().filter(pk=precinct_id).first()
            if precinct is None:
                raise GeographyError(
                    {"save": "This precinct no longer exists"}, HTTPStatus.NOT_FOUND
                )

            target_city_id = cid if cid is not None else precinct.city_id
            target_name = name if name is not None else precinct.precinct_name
            target_const_id = (
                parsed_const if const_supplied else precinct.constituency_id
            )

            old_const_id = precinct.constituency_id
            const_changed = target_const_id != old_const_id
            name_changed = target_name != precinct.precinct_name
            city_changed = target_city_id != precinct.city_id

            if not (const_changed or name_changed or city_changed):
                return precinct, False

            if city_changed:
                require_unused_for_parent_change("precinct", precinct)

            if (
                Precinct.objects.filter(city_id=target_city_id, precinct_name=target_name)
                .exclude(pk=precinct_id)
                .exists()
            ):
                raise GeographyError(
                    {"name": "A precinct with this name already exists in this city"},
                    HTTPStatus.CONFLICT,
                )
            if target_const_id is not None and (
                const_supplied or target_city_id != precinct.city_id
            ):
                _check_same_city_constituency(target_const_id, target_city_id)

            now = timezone.now()
            if const_changed and any(
                _as_utc(e.start_date) <= now < _as_utc(e.end_date) for e in elections
            ):
                raise GeographyError(
                    {
                        "constituency_id": (
                            "This precinct participates in an election that has started; "
                            "its constituency cannot change until the election ends."
                        )
                    },
                    HTTPStatus.CONFLICT,
                )
            if name_changed and any(
                _as_utc(e.start_date) <= now
                and _retained_ballot_exists(e.pk, precinct_id)
                for e in elections
            ):
                raise GeographyError(
                    {
                        "save": (
                            "This precinct has a ballot for a started election "
                            "and cannot be renamed"
                        )
                    },
                    HTTPStatus.CONFLICT,
                )

            changes: list[str] = []
            update_fields: list[str] = []
            if city_changed:
                changes.append(f"city: {precinct.city_id} -> {target_city_id}")
                precinct.city_id = target_city_id
                update_fields.append("city")
            if name_changed:
                changes.append(f"name: {precinct.precinct_name} -> {target_name}")
                precinct.precinct_name = target_name
                update_fields.append("precinct_name")
            if const_changed:
                changes.append(f"constituency_id: {old_const_id} -> {target_const_id}")
                precinct.constituency_id = target_const_id
                update_fields.append("constituency")

            precinct.full_clean()
            precinct.save(update_fields=update_fields)
            AuditEvent.log(
                action=AuditAction.GEOGRAPHY_UPDATED,
                actor_user_id=actor_user_id,
                table_name="precinct",
                row_id=precinct.precinct_id,
                summary="; ".join(changes),
            )
            if const_changed:
                if target_const_id is not None:
                    AuditEvent.log(
                        action=AuditAction.PRECINCT_CONSTITUENCY_LINKED,
                        actor_user_id=actor_user_id,
                        table_name="precinct",
                        row_id=precinct.precinct_id,
                        summary=f"constituency_id: {old_const_id or 'none'} -> {target_const_id}",
                    )
                else:
                    AuditEvent.log(
                        action=AuditAction.PRECINCT_CONSTITUENCY_UNLINKED,
                        actor_user_id=actor_user_id,
                        table_name="precinct",
                        row_id=precinct.precinct_id,
                        summary=f"constituency_id: {old_const_id} -> none",
                    )
    except IntegrityError:
        raise GeographyError(
            {"name": "A precinct with this name already exists in this city"},
            HTTPStatus.CONFLICT,
        ) from None
    return precinct, True


def delete_precinct(precinct_id: int, *, actor_user_id: int) -> str:
    return _delete_unit("precinct", Precinct, precinct_id, actor_user_id=actor_user_id)


def _delete_unit(
    level: str,
    model: type[models.Model],
    unit_id: int,
    *,
    actor_user_id: int,
) -> str:
    noun = GEOGRAPHY_LEVELS[level].lower()
    _validate_positive_id(unit_id, "save", f"Select an existing {noun}")
    table_name = model._meta.db_table
    try:
        with transaction.atomic():
            require_administrator(actor_user_id)
            unit = model.objects.select_for_update().filter(pk=unit_id).first()
            if unit is None:
                raise GeographyError(
                    {"save": f"This {noun} no longer exists"}, HTTPStatus.NOT_FOUND
                )
            if level == "precinct":
                ballot_model = _get_model("elections", "Ballot")
                if (
                    ballot_model is not None
                    and ballot_model.objects.filter(precinct_id=unit_id).exists()
                ):
                    raise GeographyError(
                        {"save": "This precinct has retained ballots and cannot be deleted"},
                        HTTPStatus.CONFLICT,
                    )
            blocker = delete_blocker(level, unit_id)
            if blocker is not None:
                raise GeographyError({"save": blocker}, HTTPStatus.CONFLICT)

            deleted_name, summary = _unit_name_and_summary(level, unit)
            unit.delete()
            AuditEvent.log(
                action=AuditAction.GEOGRAPHY_DELETED,
                actor_user_id=actor_user_id,
                table_name=table_name,
                row_id=unit_id,
                summary=summary,
            )
    except ProtectedError:
        raise GeographyError(
            {"save": f"This {noun} is still in use and can't be deleted"},
            HTTPStatus.CONFLICT,
        ) from None
    return deleted_name


def _unit_name_and_summary(level: str, unit: Any) -> tuple[str, str]:
    if level == "state":
        return unit.state_name, f"code={unit.state_code}; name={unit.state_name}"
    if level == "county":
        return unit.county_name, f"state_id={unit.state_id}; name={unit.county_name}"
    if level == "city":
        return unit.city_name, f"county_id={unit.county_id}; name={unit.city_name}"
    if level == "constituency":
        return (
            unit.constituency_name,
            f"city_id={unit.city_id}; name={unit.constituency_name}",
        )
    return unit.precinct_name, f"city_id={unit.city_id}; name={unit.precinct_name}"


# ---------------------------------------------------------------------------
# ZIP+4 parsing, coverage, snapshots, and voter precinct assignment
# ---------------------------------------------------------------------------


def parse_zip_plus4(text: str, field: str = "zip_start") -> tuple[str, str]:
    """Split ``52242-1234`` (hyphen optional) or raise PrecinctError."""
    match = _ZIP_PLUS4_RE.fullmatch((text or "").strip())
    if match is None:
        raise PrecinctError({field: "Enter a ZIP+4 such as 52242-1234"})
    return match.group(1), match.group(2)


def parse_zip_range(start: str, end: str = "") -> ZipRange:
    """Parse one ZIP+4 code or an inclusive range up to MAX_RANGE codes."""
    zip_code, first = parse_zip_plus4(start, "zip_start")
    cleaned_end = (end or "").strip()
    if not cleaned_end:
        return ZipRange(zip_code, first, first)
    if _PLUS4_RE.fullmatch(cleaned_end):
        last = cleaned_end
    else:
        end_zip, last = parse_zip_plus4(cleaned_end, "zip_end")
        if end_zip != zip_code:
            raise PrecinctError(
                {"zip_end": "A range must stay within one five-digit ZIP"}
            )
    if int(last) < int(first):
        raise PrecinctError({"zip_end": "The range end must not precede its start"})
    zip_range = ZipRange(zip_code, first, last)
    if zip_range.size > MAX_RANGE:
        raise PrecinctError({"zip_end": f"A range may cover at most {MAX_RANGE:,} codes"})
    return zip_range


def compress_zip_ranges(codes: Iterable[tuple[str, str]]) -> list[ZipRange]:
    """Collapse (zip, add-on) pairs into consecutive sorted ranges."""
    ranges: list[ZipRange] = []
    for zip_code, plus4 in sorted(codes):
        if (
            ranges
            and ranges[-1].zip_code == zip_code
            and int(ranges[-1].last) + 1 == int(plus4)
        ):
            ranges[-1] = ZipRange(zip_code, ranges[-1].first, plus4)
        else:
            ranges.append(ZipRange(zip_code, plus4, plus4))
    return ranges


def zip_ranges_for_precinct(precinct_id: int) -> list[ZipRange]:
    rows = PrecinctZipCoverage.objects.filter(precinct_id=precinct_id).values_list(
        "zip_code", "zip_plus4"
    )
    return compress_zip_ranges(rows)


def _snapshot_model() -> type[models.Model] | None:
    return _get_model("elections", "EligibilitySnapshot") or _get_model(
        "elections", "ElectionEligibilitySnapshot"
    )


def snapshot_started_elections(actor_user_id: int = SYSTEM_ACTOR_ID) -> int:
    """Fix eligibility for every started election lacking an eligibility snapshot."""
    election_model = _get_model("elections", "Election")
    ep_model = _get_model("elections", "ElectionPrecinct")
    elig_model = _get_model("elections", "ElectionEligibility")
    snap_model = _snapshot_model()
    account_model = _get_model("accounts", "Account")
    if (
        election_model is None
        or ep_model is None
        or elig_model is None
        or snap_model is None
        or account_model is None
    ):
        return 0

    address_model = _get_model("accounts", "Address")
    taken = 0
    with transaction.atomic():
        now = timezone.now()
        snapped_ids = set(
            snap_model.objects.values_list("election_id", flat=True)
        )
        pending_ids = [
            e.pk
            for e in election_model.objects.order_by("pk")
            if e.pk not in snapped_ids and _as_utc(e.start_date) <= now
        ]
        for election_id in pending_ids:
            election_model.objects.select_for_update().filter(pk=election_id).first()
            if snap_model.objects.filter(election_id=election_id).exists():
                continue
            participating_ids = set(
                ep_model.objects.filter(election_id=election_id).values_list(
                    "precinct_id", flat=True
                )
            )
            eligible_voters = list(
                account_model.objects.filter(
                    account_status="Approved",
                    precinct_id__in=participating_ids,
                    **_account_role_filter(account_model, "Voter"),
                )
            )
            zips_by_user: dict[int, str] = {}
            if address_model is not None and eligible_voters:
                user_ids = [v.pk for v in eligible_voters]
                zips_by_user = {
                    uid: z
                    for uid, z in address_model.objects.filter(
                        user_id__in=user_ids, zip_code__isnull=False
                    ).values_list("user_id", "zip_code")
                    if z
                }
            else:
                zips_by_user = {
                    v.pk: v.zip_code
                    for v in eligible_voters
                    if getattr(v, "zip_code", None)
                }

            rows = [
                elig_model(
                    election_id=election_id,
                    user_id=voter.pk,
                    zip_at_start=zips_by_user[voter.pk],
                    precinct_id=voter.precinct_id,
                )
                for voter in eligible_voters
                if voter.pk in zips_by_user
            ]
            if rows:
                elig_model.objects.bulk_create(rows, ignore_conflicts=True)
            count = len(rows)
            snap_model.objects.create(
                election_id=election_id, taken_at=now, voter_count=count
            )
            AuditEvent.log(
                action=AuditAction.ELIGIBILITY_SNAPSHOT_TAKEN,
                actor_user_id=actor_user_id,
                table_name="election",
                row_id=election_id,
                result_count=count,
                summary=f"eligible voters: {count}",
            )
            taken += 1
    return taken


def _account_zip_pair(account: Any) -> tuple[str | None, str | None]:
    address_model = _get_model("accounts", "Address")
    if address_model is not None:
        pair = (
            address_model.objects.filter(user_id=account.pk)
            .values_list("zip_code", "zip_plus4")
            .first()
        )
        return pair if pair is not None else (None, None)
    return getattr(account, "zip_code", None), getattr(account, "zip_plus4", None)


def _apply_voter_precinct(
    account: Any, covering_precinct_id: int | None, actor_user_id: int
) -> bool:
    current = account.precinct_id
    if current == covering_precinct_id:
        return False
    account.precinct_id = covering_precinct_id
    account.save(update_fields=["precinct"])
    AuditEvent.log(
        action=AuditAction.VOTER_PRECINCT_ASSIGNED,
        actor_user_id=actor_user_id,
        affected_user_id=account.pk,
        table_name="account",
        row_id=account.pk,
        summary=f"precinct_id: {current or 'unassigned'} -> {covering_precinct_id or 'unassigned'}",
    )
    return True


def assign_voter_precinct(
    account: Any, actor_user_id: int = SYSTEM_ACTOR_ID
) -> int | None:
    """Assign a Voter account to the precinct covering its ZIP+4 address."""
    account_model = _get_model("accounts", "Account")
    if account_model is None:
        return None
    user_id = account if isinstance(account, int) else account.pk
    with transaction.atomic():
        snapshot_started_elections()
        locked = (
            account_model.objects.select_for_update()
            .filter(pk=user_id)
            .first()
        )
        if locked is None or _account_role_name(locked) != "Voter":
            return None
        zip_code, zip_plus4 = _account_zip_pair(locked)
        covering: int | None = None
        if zip_code and zip_plus4:
            covering = (
                PrecinctZipCoverage.objects.filter(
                    zip_code=zip_code, zip_plus4=zip_plus4
                )
                .values_list("precinct_id", flat=True)
                .first()
            )
        _apply_voter_precinct(locked, covering, actor_user_id)
        return covering


def reassign_zip_range(zip_range: ZipRange, *, actor_user_id: int) -> int:
    """Recompute precinct assignments for Voters whose ZIP+4 falls in zip_range."""
    account_model = _get_model("accounts", "Account")
    if account_model is None:
        return 0
    address_model = _get_model("accounts", "Address")
    coverage = dict(
        PrecinctZipCoverage.objects.filter(
            zip_code=zip_range.zip_code,
            zip_plus4__gte=zip_range.first,
            zip_plus4__lte=zip_range.last,
        ).values_list("zip_plus4", "precinct_id")
    )
    changed = 0
    if address_model is not None:
        addr_rows = list(
            address_model.objects.filter(
                zip_code=zip_range.zip_code,
                zip_plus4__gte=zip_range.first,
                zip_plus4__lte=zip_range.last,
            ).values_list("user_id", "zip_plus4")
        )
        if not addr_rows:
            return 0
        plus4_by_user = dict(addr_rows)
        voters = list(
            account_model.objects.select_for_update().filter(
                pk__in=plus4_by_user.keys(),
                **_account_role_filter(account_model, "Voter"),
            )
        )
        for voter in voters:
            covering = coverage.get(plus4_by_user[voter.pk])
            if _apply_voter_precinct(voter, covering, actor_user_id):
                changed += 1
        return changed

    voters = list(
        account_model.objects.select_for_update().filter(
            zip_code=zip_range.zip_code,
            zip_plus4__gte=zip_range.first,
            zip_plus4__lte=zip_range.last,
            **_account_role_filter(account_model, "Voter"),
        )
    )
    for voter in voters:
        covering = coverage.get(getattr(voter, "zip_plus4", ""))
        if _apply_voter_precinct(voter, covering, actor_user_id):
            changed += 1
    return changed


def add_zip_coverage(
    precinct_id: int, zip_range: ZipRange, *, actor_user_id: int
) -> int:
    """Add non-overlapping ZIP+4 coverage to a precinct and reassign voters."""
    if zip_range.size > MAX_RANGE:
        raise PrecinctError({"zip_end": f"A range may cover at most {MAX_RANGE:,} codes"})
    try:
        with transaction.atomic():
            require_administrator(actor_user_id)
            lock_precinct(precinct_id)
            require_unfrozen(precinct_id)
            snapshot_started_elections()
            existing = list(
                PrecinctZipCoverage.objects.select_for_update()
                .filter(
                    zip_code=zip_range.zip_code,
                    zip_plus4__gte=zip_range.first,
                    zip_plus4__lte=zip_range.last,
                )
                .values_list("zip_plus4", "precinct_id")
            )
            conflicts = sorted({p_id for _, p_id in existing} - {precinct_id})
            if conflicts:
                names = list(
                    Precinct.objects.filter(pk__in=conflicts)
                    .order_by("precinct_name")
                    .values_list("precinct_name", flat=True)
                )
                raise PrecinctError(
                    {"zip_start": "Already covered by another precinct: " + ", ".join(names)},
                    HTTPStatus.CONFLICT,
                )
            owned = {plus4 for plus4, _ in existing}
            new_codes = [code for code in zip_range.codes() if code not in owned]
            if not new_codes:
                return 0
            PrecinctZipCoverage.objects.bulk_create(
                [
                    PrecinctZipCoverage(
                        zip_code=zip_range.zip_code,
                        zip_plus4=code,
                        precinct_id=precinct_id,
                    )
                    for code in new_codes
                ]
            )
            AuditEvent.log(
                action=AuditAction.PRECINCT_COVERAGE_ADDED,
                actor_user_id=actor_user_id,
                table_name="precinct",
                row_id=precinct_id,
                summary=f"{zip_range} ({len(new_codes)} codes)",
            )
            reassign_zip_range(zip_range, actor_user_id=actor_user_id)
    except IntegrityError:
        raise PrecinctError(
            {
                "zip_start": (
                    "Another precinct covered one of these codes. Reload and try again."
                )
            },
            HTTPStatus.CONFLICT,
        ) from None
    return len(new_codes)


def remove_zip_coverage(
    precinct_id: int, zip_range: ZipRange, *, actor_user_id: int
) -> int:
    """Remove ZIP+4 coverage from a precinct and unassign affected voters."""
    with transaction.atomic():
        require_administrator(actor_user_id)
        lock_precinct(precinct_id)
        require_unfrozen(precinct_id)
        snapshot_started_elections()
        removed, _ = PrecinctZipCoverage.objects.filter(
            precinct_id=precinct_id,
            zip_code=zip_range.zip_code,
            zip_plus4__gte=zip_range.first,
            zip_plus4__lte=zip_range.last,
        ).delete()
        if not removed:
            raise PrecinctError(
                {"zip_start": "This precinct does not cover those codes"}
            )
        AuditEvent.log(
            action=AuditAction.PRECINCT_COVERAGE_REMOVED,
            actor_user_id=actor_user_id,
            table_name="precinct",
            row_id=precinct_id,
            summary=f"{zip_range} ({removed} codes)",
        )
        reassign_zip_range(zip_range, actor_user_id=actor_user_id)
    return int(removed)


# ---------------------------------------------------------------------------
# Precinct profile & Poll Manager assignments
# ---------------------------------------------------------------------------


def _validate_profile_fields(values: dict[str, str]) -> dict[str, str]:
    errors: dict[str, str] = {}
    cleaned: dict[str, str] = {}
    for field in PROFILE_FIELDS:
        raw = values.get(field, "")
        if not str(raw or "").strip():
            errors[field] = "This field is required"
            continue
        if field == "office_phone":
            text = str(raw).strip()
            digits = normalize_phone(text)
            if not _PHONE_TEXT_RE.fullmatch(text) or not digits or not PHONE_10_RE.fullmatch(digits):
                errors[field] = "Enter a 10-digit phone number"
            else:
                cleaned[field] = digits
        elif field == "office_email":
            email = normalize_email(str(raw))
            if not EMAIL_RE.fullmatch(email) or len(email) > 255:
                errors[field] = "Enter a valid email address"
            else:
                cleaned[field] = email
        else:
            text = normalize_whitespace(str(raw))
            if not text:
                errors[field] = "This field is required"
            elif has_control_chars(text):
                errors[field] = "Contains characters that are not allowed"
            elif len(text) > 255:
                errors[field] = "Must be at most 255 characters"
            else:
                cleaned[field] = text
    if errors:
        raise PrecinctError(errors)
    return cleaned


def save_precinct_profile(
    precinct_id: int,
    *,
    actor_user_id: int,
    polling_location: str = "",
    office_name: str = "",
    office_phone: str = "",
    office_email: str = "",
    office_mailing_address: str = "",
) -> bool:
    """Create or update a precinct's polling location and election-office contact."""
    cleaned = _validate_profile_fields(
        {
            "polling_location": polling_location,
            "office_name": office_name,
            "office_phone": office_phone,
            "office_email": office_email,
            "office_mailing_address": office_mailing_address,
        }
    )
    with transaction.atomic():
        require_administrator(actor_user_id)
        lock_precinct(precinct_id)
        previous = (
            PrecinctProfile.objects.select_for_update()
            .filter(precinct_id=precinct_id)
            .first()
        )
        if previous is None:
            PrecinctProfile.objects.create(precinct_id=precinct_id, **cleaned)
            changed = list(PROFILE_FIELDS)
            verb = "created"
        else:
            changed = [
                name for name in PROFILE_FIELDS if getattr(previous, name) != cleaned[name]
            ]
            if not changed:
                return False
            for name in changed:
                setattr(previous, name, cleaned[name])
            previous.save(update_fields=changed)
            verb = "changed"
        AuditEvent.log(
            action=AuditAction.PRECINCT_PROFILE_SAVED,
            actor_user_id=actor_user_id,
            table_name="precinct",
            row_id=precinct_id,
            summary=f"{verb}: {', '.join(changed)}",
        )
    return True


def _lock_poll_manager(manager_id: int) -> Any:
    account_model = _get_model("accounts", "Account")
    if (
        account_model is None
        or type(manager_id) is not int
        or not 0 < manager_id <= POSITIVE_INT_MAX
    ):
        raise PrecinctError({"manager_id": "Select a Poll Manager"})
    account = (
        account_model.objects.select_for_update().filter(pk=manager_id).first()
    )
    if account is None or _account_role_name(account) != "Poll Manager":
        raise PrecinctError(
            {"manager_id": "Only accounts with the Poll Manager role can be assigned"}
        )
    return account


def precinct_managers(precinct_id: int) -> list[tuple[int, str]]:
    """Return Poll Managers linked to a precinct as (account_id, display_name)."""
    account_model = _get_model("accounts", "Account")
    if account_model is None:
        return []
    accounts = account_model.objects.filter(
        precinct_id=precinct_id,
        **_account_role_filter(account_model, "Poll Manager"),
    )
    rows = [(acc.pk, str(getattr(acc, "name", "") or acc.pk)) for acc in accounts]
    return sorted(rows, key=lambda item: (item[1], item[0]))


def assign_precinct_manager(
    precinct_id: int, manager_id: int, *, actor_user_id: int
) -> bool:
    """Assign a Poll Manager to manage a precinct, moving them if needed."""
    with transaction.atomic():
        require_administrator(actor_user_id)
        lock_precinct(precinct_id)
        account = _lock_poll_manager(manager_id)
        if account.precinct_id == precinct_id:
            return False
        previous_id = account.precinct_id
        account.precinct_id = precinct_id
        account.save(update_fields=["precinct"])
        AuditEvent.log(
            action=AuditAction.PRECINCT_MANAGER_ASSIGNED,
            actor_user_id=actor_user_id,
            affected_user_id=manager_id,
            table_name="precinct",
            row_id=precinct_id,
            summary=f"previous precinct_id: {previous_id or 'none'}",
        )
    return True


def unassign_precinct_manager(
    precinct_id: int, manager_id: int, *, actor_user_id: int
) -> None:
    """Remove a Poll Manager assignment from a precinct."""
    with transaction.atomic():
        require_administrator(actor_user_id)
        lock_precinct(precinct_id)
        account = _lock_poll_manager(manager_id)
        if account.precinct_id != precinct_id:
            raise PrecinctError(
                {"manager_id": "That Poll Manager is not assigned to this precinct"},
                HTTPStatus.NOT_FOUND,
            )
        account.precinct_id = None
        account.save(update_fields=["precinct"])
        AuditEvent.log(
            action=AuditAction.PRECINCT_MANAGER_UNASSIGNED,
            actor_user_id=actor_user_id,
            affected_user_id=manager_id,
            table_name="precinct",
            row_id=precinct_id,
            summary="unassigned",
        )
