"""Django domain services for elections, eligibility snapshots, ballots, and result release."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from http import HTTPStatus
import re
from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import Prefetch
from django.utils import timezone

from auditing.models import AuditAction, AuditEvent
from common.messaging import send_email_safe
from common.timezones import (
    CENTRAL,
    CENTRAL_TIME_ZONE,
    central_to_utc,
    utc_to_central,
)
from common.validators import (
    POSITIVE_INT_MAX,
    has_control_chars,
    normalize_whitespace,
    parse_positive_int,
)
from elections.models import (
    Ballot,
    Candidate,
    Election,
    ElectionEligibility,
    ElectionPrecinct,
    ElectionStatus,
    EligibilitySnapshot,
    ManagerAssignment,
    Race,
    RaceApplicability,
)

NAME_LIMIT = 255
TEXT_LIMIT = 5000
TERM_LENGTH_LIMIT = 10
PRECINCT_LIMIT = 500

DUPLICATE_ELECTION = "An election with this title already exists"
DUPLICATE_RACE = "A race with this title already exists in this election"
DUPLICATE_CANDIDATE = "A candidate with this name already exists in this race"
MISSING_PRECINCTS = "Select precincts from the list"
RACE_ALREADY_RELEASED = "This race's results were already released."

_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class ElectionError(Exception):
    """Domain or validation error carrying field messages and an HTTP status code."""

    def __init__(
        self, errors: dict[str, str], status_code: int = HTTPStatus.BAD_REQUEST
    ) -> None:
        self.errors = errors
        self.status_code = int(status_code)
        super().__init__(next(iter(errors.values()), "Election operation failed."))


class BallotError(Exception):
    """Ballot authorization, validation, or lifecycle conflict error."""

    def __init__(
        self, errors: dict[str, str], status_code: int = HTTPStatus.BAD_REQUEST
    ) -> None:
        self.errors = errors
        self.status_code = int(status_code)
        super().__init__(next(iter(errors.values()), "Ballot operation failed."))


def _require_actor(
    actor: Any,
    allowed_roles: frozenset[str],
    error_cls: type[ElectionError] | type[BallotError],
) -> int:
    if (
        actor is None
        or not getattr(actor, "is_authenticated", False)
        or getattr(actor, "account_status", None) != "Approved"
        or getattr(actor, "must_change_password", True)
        or getattr(actor, "role", None) not in allowed_roles
    ):
        raise error_cls({"access": "Access denied."}, HTTPStatus.FORBIDDEN)
    return int(actor.user_id)


def _positive_int(
    value: Any,
    field: str,
    message: str,
    error_cls: type[ElectionError] | type[BallotError] = ElectionError,
) -> int:
    parsed = parse_positive_int(value)
    if parsed is None:
        raise error_cls({field: message}, HTTPStatus.BAD_REQUEST)
    return parsed


def _parse_date(value: str) -> date | None:
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _parse_time(value: str) -> time | None:
    text = value.strip()
    if not _TIME_RE.fullmatch(text):
        return None
    hours, minutes = text.split(":")
    return time(int(hours), int(minutes))


def _to_utc(
    value: datetime,
    tz_name: str,
    field: str,
    error_cls: type[ElectionError] | type[BallotError],
) -> datetime:
    if tz_name == CENTRAL_TIME_ZONE:
        try:
            return central_to_utc(value)
        except ValueError as exc:
            raise error_cls({field: str(exc)}, HTTPStatus.BAD_REQUEST) from None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_datetime_input(
    value: datetime | str | None,
    tz_name: str,
    field: str,
    error_cls: type[ElectionError] | type[BallotError],
) -> datetime:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip())
        except ValueError as exc:
            raise error_cls(
                {field: "Enter a valid date and time."}, HTTPStatus.BAD_REQUEST
            ) from exc
    else:
        raise error_cls(
            {field: "Enter a start and end date and time."}, HTTPStatus.BAD_REQUEST
        )
    if dt.microsecond:
        dt = dt.replace(microsecond=0)
    return _to_utc(dt, tz_name, field, error_cls)


def _checked_name(value: Any, label: str) -> tuple[str, str | None]:
    name = normalize_whitespace(value if isinstance(value, str) else "")
    if not name:
        return name, f"{label} is required"
    if len(name) > NAME_LIMIT:
        return name, f"{label} must be at most {NAME_LIMIT} characters"
    if has_control_chars(name):
        return name, f"{label} contains characters that are not allowed"
    return name, None


def _checked_optional_text(value: Any, label: str) -> tuple[str | None, str | None]:
    if value is None:
        return None, None
    text = str(value).strip()
    if not text:
        return None, None
    if len(text) > TEXT_LIMIT:
        return text, f"{label} must be at most {TEXT_LIMIT} characters"
    if has_control_chars(text, allow_multiline=True):
        return text, f"{label} contains characters that are not allowed"
    return text, None


def _checked_precinct_ids(
    raw_ids: Sequence[int | str] | None,
) -> tuple[list[int], str | None]:
    if not raw_ids:
        return [], "Select at least one precinct"
    if len(raw_ids) > PRECINCT_LIMIT:
        return [], f"Select at most {PRECINCT_LIMIT} precincts"
    parsed: list[int] = []
    for item in raw_ids:
        num = parse_positive_int(item)
        if num is None:
            return [], MISSING_PRECINCTS
        parsed.append(num)
    if len(set(parsed)) != len(parsed):
        return [], "Each precinct can only be picked once"
    return sorted(parsed), None


def _validate_election_payload(
    data: dict[str, Any], *, creating: bool
) -> tuple[str, datetime, datetime, list[int]]:
    errors: dict[str, str] = {}
    raw_title = data.get("title") if "title" in data else data.get("name", "")
    title, problem = _checked_name(raw_title, "Election title")
    if problem:
        errors["title"] = problem

    tz_name = str(data.get("time_zone", CENTRAL_TIME_ZONE))
    if tz_name not in ("UTC", CENTRAL_TIME_ZONE):
        errors["time_zone"] = "Select a supported time zone"

    start_utc: datetime | None = None
    end_utc: datetime | None = None
    if "start_date" in data and "polling_date" not in data:
        try:
            start_utc = _parse_datetime_input(
                data.get("start_date"), tz_name, "start_time", ElectionError
            )
        except ElectionError as exc:
            errors.update(exc.errors)
        try:
            end_utc = _parse_datetime_input(
                data.get("end_date"), tz_name, "end_time", ElectionError
            )
        except ElectionError as exc:
            errors.update(exc.errors)
        if start_utc and end_utc and end_utc <= start_utc:
            errors["end_time"] = "The end time must be after the start time"
    else:
        polling_str = str(data.get("polling_date", "")).strip()
        closing_str = str(data.get("end_date", "")).strip()
        start_str = str(data.get("start_time", "")).strip()
        end_str = str(data.get("end_time", "")).strip()

        polling_day = _parse_date(polling_str) if polling_str else None
        today = datetime.now(
            CENTRAL if tz_name == CENTRAL_TIME_ZONE else UTC
        ).date()
        if polling_day is None:
            errors["polling_date"] = "Enter the polling date as YYYY-MM-DD"
        elif creating and polling_day < today:
            errors["polling_date"] = "The polling date cannot be in the past"

        closing_day = _parse_date(closing_str) if closing_str else polling_day
        if closing_str and closing_day is None:
            errors["end_date"] = "Enter the closing date as YYYY-MM-DD"

        starts = _parse_time(start_str)
        ends = _parse_time(end_str)
        if starts is None:
            errors["start_time"] = "Enter the start time as HH:MM"
        if ends is None:
            errors["end_time"] = "Enter the end time as HH:MM"
        elif (
            starts is not None
            and polling_day is not None
            and closing_day is not None
            and datetime.combine(closing_day, ends) <= datetime.combine(polling_day, starts)
        ):
            errors["end_time"] = "The end time must be after the start time"

        if "time_zone" not in errors:
            if polling_day is not None and starts is not None and "start_time" not in errors:
                try:
                    start_utc = _to_utc(
                        datetime.combine(polling_day, starts),
                        tz_name,
                        "start_time",
                        ElectionError,
                    )
                except ElectionError as exc:
                    errors.update(exc.errors)
            if closing_day is not None and ends is not None and "end_time" not in errors:
                try:
                    end_utc = _to_utc(
                        datetime.combine(closing_day, ends),
                        tz_name,
                        "end_time",
                        ElectionError,
                    )
                except ElectionError as exc:
                    errors.update(exc.errors)

    precinct_ids, problem = _checked_precinct_ids(data.get("precinct_ids"))
    if problem:
        errors["precinct_ids"] = problem
    else:
        from geography.models import Precinct

        existing_ids = set(
            Precinct.objects.filter(precinct_id__in=precinct_ids).values_list(
                "precinct_id", flat=True
            )
        )
        if len(existing_ids) != len(precinct_ids):
            errors["precinct_ids"] = MISSING_PRECINCTS

    if errors:
        raise ElectionError(errors, HTTPStatus.BAD_REQUEST)
    assert start_utc is not None and end_utc is not None
    return title, start_utc, end_utc, precinct_ids


def _retained_ballot_exists(
    election_id: int, *, precinct_id: int | None = None
) -> bool:
    qs = Ballot.objects.filter(election_id=election_id)
    if precinct_id is not None:
        qs = qs.filter(precinct_id=precinct_id)
    return qs.exists()


def _require_editable_election(
    election_id: int, *, verb: str = "edited"
) -> Election:
    election = (
        Election.objects.select_for_update().filter(election_id=election_id).first()
    )
    if election is None:
        raise ElectionError(
            {"save": "This election no longer exists"}, HTTPStatus.NOT_FOUND
        )
    if election.election_status != ElectionStatus.SCHEDULED:
        raise ElectionError(
            {"save": f"This election has opened and can no longer be {verb}"},
            HTTPStatus.CONFLICT,
        )
    if timezone.now() >= election.start_date and _retained_ballot_exists(election_id):
        raise ElectionError(
            {"save": "Ballot sources are frozen after the election starts"},
            HTTPStatus.CONFLICT,
        )
    return election


def _sync_race_unopposed(race: Race) -> None:
    is_unopposed = Candidate.objects.filter(race_id=race.race_id).count() <= 1
    if race.unopposed != is_unopposed:
        race.unopposed = is_unopposed
        race.save(update_fields=["unopposed"])


def _validate_race_payload(
    race_data: dict[str, Any],
    election_id: int,
    election_precincts: set[int],
    *,
    creating: bool,
) -> dict[str, Any]:
    from geography.models import ElectoralConstituency

    errors: dict[str, str] = {}
    raw_name = (
        race_data.get("race_title")
        if "race_title" in race_data
        else race_data.get("name", "")
    )
    name, problem = _checked_name(raw_name, "Race title")
    if problem:
        errors["race_title"] = problem

    office_name: str | None = None
    if "office_name" in race_data and race_data["office_name"] is not None:
        office_name, problem = _checked_name(race_data["office_name"], "Office name")
        if problem:
            errors["office_name"] = problem

    constituency_id: int | None = None
    if "constituency_id" in race_data and race_data["constituency_id"] is not None:
        raw_cid = str(race_data["constituency_id"]).strip()
        cid = parse_positive_int(raw_cid)
        if cid is None:
            errors["constituency_id"] = "Select a constituency"
        elif not ElectoralConstituency.objects.filter(constituency_id=cid).exists():
            errors["constituency_id"] = "Select an existing constituency"
        else:
            constituency_id = cid

    term_years: int | None = None
    term_key = (
        "term_length"
        if "term_length" in race_data
        else ("term_length_years" if "term_length_years" in race_data else None)
    )
    if term_key is not None and race_data[term_key] is not None:
        raw_term = str(race_data[term_key]).strip()
        if (
            not raw_term.isascii()
            or not raw_term.isdecimal()
            or not 1 <= int(raw_term) <= TERM_LENGTH_LIMIT
        ):
            errors["term_length"] = (
                f"Enter a term length from 1 to {TERM_LENGTH_LIMIT} years"
            )
        else:
            term_years = int(raw_term)

    display_order = 0
    if "display_order" in race_data and race_data["display_order"] is not None:
        try:
            display_order = int(race_data["display_order"])
        except (TypeError, ValueError):
            display_order = -1
        if not 0 <= display_order <= POSITIVE_INT_MAX:
            errors["display_order"] = "Display order must be zero or positive"

    precinct_ids, problem = _checked_precinct_ids(race_data.get("precinct_ids"))
    if problem:
        errors["precinct_ids"] = problem
    elif any(pid not in election_precincts for pid in precinct_ids):
        errors["precinct_ids"] = "Pick precincts that take part in this election"

    if errors:
        raise ElectionError(errors, HTTPStatus.BAD_REQUEST)

    return {
        "name": name,
        "office_name": office_name,
        "constituency_id": constituency_id,
        "term_length_years": term_years,
        "display_order": display_order,
        "precinct_ids": precinct_ids,
        "creating": creating,
        "election_id": election_id,
    }


def _validate_candidate_payload(cand_data: dict[str, Any]) -> dict[str, Any]:
    errors: dict[str, str] = {}
    raw_name = (
        cand_data.get("full_name")
        if "full_name" in cand_data
        else cand_data.get("name", "")
    )
    name, problem = _checked_name(raw_name, "Candidate name")
    if problem:
        errors["full_name"] = problem

    party: str | None = None
    raw_party = cand_data.get("party_affiliation")
    if raw_party is not None:
        cleaned_party = normalize_whitespace(str(raw_party))
        if len(cleaned_party) > NAME_LIMIT:
            errors["party_affiliation"] = (
                f"Party affiliation must be at most {NAME_LIMIT} characters"
            )
        elif has_control_chars(cleaned_party):
            errors["party_affiliation"] = (
                "Party affiliation contains characters that are not allowed"
            )
        else:
            party = cleaned_party or None

    biography, problem = _checked_optional_text(
        cand_data.get("biography"), "Biography"
    )
    if problem:
        errors["biography"] = problem

    platform_summary, problem = _checked_optional_text(
        cand_data.get("platform_summary"), "Platform summary"
    )
    if problem:
        errors["platform_summary"] = problem

    display_order = 0
    if "display_order" in cand_data and cand_data["display_order"] is not None:
        try:
            display_order = int(cand_data["display_order"])
        except (TypeError, ValueError):
            display_order = -1
        if not 0 <= display_order <= POSITIVE_INT_MAX:
            errors["display_order"] = "Display order must be zero or positive"

    if errors:
        raise ElectionError(errors, HTTPStatus.BAD_REQUEST)
    return {
        "name": name,
        "party_affiliation": party,
        "biography": biography,
        "platform_summary": platform_summary,
        "display_order": display_order,
    }


def _prefix_error(prefix: str, exc: ElectionError) -> ElectionError:
    return ElectionError(
        {f"{prefix}.{key}": msg for key, msg in exc.errors.items()},
        exc.status_code,
    )


def _save_setup_races(
    election_id: int,
    races: Sequence[dict[str, Any]],
    actor_user_id: int,
    election_precincts: set[int],
    *,
    adding: bool = False,
) -> bool:
    changed = False
    for race_index, setup in enumerate(races):
        race_path = f"races.{race_index}"
        existing_race_id = setup.get("existing_race_id") or setup.get("race_id")
        race_payload = (
            setup["race"] if isinstance(setup.get("race"), dict) else setup
        )
        race: Race | None = None
        try:
            if existing_race_id not in (None, ""):
                rid = parse_positive_int(existing_race_id) if not adding else None
                race = (
                    Race.objects.select_for_update()
                    .filter(race_id=rid, election_id=election_id)
                    .first()
                    if rid is not None
                    else None
                )
                if race is None:
                    raise ElectionError({"save": "Select a race in this election"})
                if isinstance(setup.get("race"), dict) or any(
                    k in setup
                    for k in ("name", "race_title", "office_name", "precinct_ids")
                ):
                    cleaned = _validate_race_payload(
                        race_payload, election_id, election_precincts, creating=False
                    )
                    if (
                        cleaned["constituency_id"] is not None
                        and cleaned["constituency_id"] != race.constituency_id
                    ):
                        raise ElectionError(
                            {"constituency_id": "A race cannot be moved to another constituency"}
                        )
                    if (
                        Race.objects.filter(election_id=election_id, name=cleaned["name"])
                        .exclude(race_id=race.race_id)
                        .exists()
                    ):
                        raise ElectionError(
                            {"race_title": DUPLICATE_RACE}, HTTPStatus.CONFLICT
                        )
                    before_pids = sorted(
                        RaceApplicability.objects.filter(
                            election_id=election_id, race_id=race.race_id
                        ).values_list("precinct_id", flat=True)
                    )
                    after_pids = cleaned["precinct_ids"]
                    race_changes: list[str] = []
                    for field, label in (
                        ("office_name", "office"),
                        ("name", "title"),
                        ("term_length_years", "term"),
                        ("display_order", "order"),
                    ):
                        new_val = cleaned[field]
                        old_val = getattr(race, field)
                        if old_val != new_val:
                            race_changes.append(f"{label}: {old_val} -> {new_val}")
                            setattr(race, field, new_val)
                    if before_pids != after_pids:
                        race_changes.append(
                            f"precincts: {','.join(map(str, before_pids)) or 'none'} -> {','.join(map(str, after_pids)) or 'none'}"
                        )
                    if race_changes:
                        race.save()
                        removed = set(before_pids) - set(after_pids)
                        added_pids = set(after_pids) - set(before_pids)
                        if removed:
                            RaceApplicability.objects.filter(
                                election_id=election_id,
                                race_id=race.race_id,
                                precinct_id__in=removed,
                            ).delete()
                        if added_pids:
                            RaceApplicability.objects.bulk_create(
                                [
                                    RaceApplicability(
                                        election_id=election_id,
                                        precinct_id=pid,
                                        race_id=race.race_id,
                                    )
                                    for pid in sorted(added_pids)
                                ]
                            )
                        AuditEvent.log(
                            action=AuditAction.RACE_UPDATED,
                            actor_user_id=actor_user_id,
                            table_name="race",
                            row_id=race.race_id,
                            summary="; ".join(race_changes),
                        )
                        changed = True
            else:
                cleaned = _validate_race_payload(
                    race_payload, election_id, election_precincts, creating=True
                )
                if Race.objects.filter(
                    election_id=election_id, name=cleaned["name"]
                ).exists():
                    raise ElectionError(
                        {"race_title": DUPLICATE_RACE}, HTTPStatus.CONFLICT
                    )
                race = Race.objects.create(
                    election_id=election_id,
                    name=cleaned["name"],
                    display_order=cleaned["display_order"],
                    office_name=cleaned["office_name"],
                    constituency_id=cleaned["constituency_id"],
                    term_length_years=cleaned["term_length_years"],
                )
                RaceApplicability.objects.bulk_create(
                    [
                        RaceApplicability(
                            election_id=election_id,
                            precinct_id=pid,
                            race_id=race.race_id,
                        )
                        for pid in cleaned["precinct_ids"]
                    ]
                )
                AuditEvent.log(
                    action=AuditAction.RACE_CREATED,
                    actor_user_id=actor_user_id,
                    table_name="race",
                    row_id=race.race_id,
                    summary=(
                        f"title={cleaned['name']}; election_id={election_id}; "
                        f"precincts={','.join(map(str, cleaned['precinct_ids']))}"
                    ),
                )
                changed = True
        except ElectionError as exc:
            raise _prefix_error(race_path, exc) from None

        candidates = setup.get("candidates") or ()
        for cand_index, cand_data in enumerate(candidates):
            cand_path = f"{race_path}.candidates.{cand_index}"
            try:
                cand_clean = _validate_candidate_payload(cand_data)
                existing_cid = cand_data.get("existing_candidate_id") or cand_data.get(
                    "candidate_id"
                )
                if existing_cid not in (None, ""):
                    cid = (
                        parse_positive_int(existing_cid)
                        if existing_race_id not in (None, "")
                        else None
                    )
                    existing_cand = (
                        Candidate.objects.select_for_update()
                        .filter(candidate_id=cid, race_id=race.race_id)
                        .first()
                        if cid is not None
                        else None
                    )
                    if existing_cand is None:
                        raise ElectionError(
                            {"save": "Select a candidate in this race"}
                        )
                    if (
                        Candidate.objects.filter(
                            race_id=race.race_id, name=cand_clean["name"]
                        )
                        .exclude(candidate_id=existing_cand.candidate_id)
                        .exists()
                    ):
                        raise ElectionError(
                            {"full_name": DUPLICATE_CANDIDATE}, HTTPStatus.CONFLICT
                        )
                    cand_changes: list[str] = []
                    if existing_cand.name != cand_clean["name"]:
                        cand_changes.append(
                            f"name: {existing_cand.name} -> {cand_clean['name']}"
                        )
                    for field, label in (
                        ("party_affiliation", "party"),
                        ("biography", "biography"),
                        ("platform_summary", "platform"),
                        ("display_order", "order"),
                    ):
                        if getattr(existing_cand, field) != cand_clean[field]:
                            cand_changes.append(f"{label} changed")
                    if cand_changes:
                        for field, val in cand_clean.items():
                            setattr(existing_cand, field, val)
                        existing_cand.save()
                        AuditEvent.log(
                            action=AuditAction.CANDIDATE_UPDATED,
                            actor_user_id=actor_user_id,
                            table_name="candidate",
                            row_id=existing_cand.candidate_id,
                            summary="; ".join(cand_changes),
                        )
                        changed = True
                else:
                    if Candidate.objects.filter(
                        race_id=race.race_id, name=cand_clean["name"]
                    ).exists():
                        raise ElectionError(
                            {"full_name": DUPLICATE_CANDIDATE}, HTTPStatus.CONFLICT
                        )
                    created_cand = Candidate.objects.create(
                        race_id=race.race_id, **cand_clean
                    )
                    AuditEvent.log(
                        action=AuditAction.CANDIDATE_CREATED,
                        actor_user_id=actor_user_id,
                        table_name="candidate",
                        row_id=created_cand.candidate_id,
                        summary=f"name={cand_clean['name']}; race_id={race.race_id}",
                    )
                    changed = True
            except ElectionError as exc:
                raise _prefix_error(cand_path, exc) from None

        _sync_race_unopposed(race)
    return changed


def refresh_election_statuses(election_id: int | None = None) -> None:
    """Apply start and end times to election statuses; Declared is never changed."""
    now = timezone.now()
    with transaction.atomic():
        close_qs = Election.objects.filter(
            election_status__in=[ElectionStatus.SCHEDULED, ElectionStatus.OPEN],
            end_date__lte=now,
        )
        open_qs = Election.objects.filter(
            election_status=ElectionStatus.SCHEDULED,
            start_date__lte=now,
        )
        if election_id is not None:
            close_qs = close_qs.filter(election_id=election_id)
            open_qs = open_qs.filter(election_id=election_id)
        close_qs.update(election_status=ElectionStatus.CLOSED)
        open_qs.update(election_status=ElectionStatus.OPEN)


def snapshot_started_elections(actor_user_id: int = 0) -> int:
    """Fix eligibility for every started election lacking an EligibilitySnapshot."""
    from accounts.models import Account

    taken = 0
    with transaction.atomic():
        now = timezone.now()
        pending_ids = list(
            Election.objects.filter(
                start_date__lte=now, eligibility_snapshot__isnull=True
            )
            .order_by("election_id")
            .values_list("election_id", flat=True)
        )
        for eid in pending_ids:
            Election.objects.select_for_update().get(pk=eid)
            if EligibilitySnapshot.objects.filter(election_id=eid).exists():
                continue
            precinct_ids = ElectionPrecinct.objects.filter(
                election_id=eid
            ).values_list("precinct_id", flat=True)
            voters = (
                Account.objects.filter(
                    role="Voter",
                    account_status="Approved",
                    precinct_id__in=precinct_ids,
                    address__zip_code__isnull=False,
                )
                .exclude(address__zip_code="")
                .select_related("address")
            )
            rows = [
                ElectionEligibility(
                    election_id=eid,
                    user_id=voter.user_id,
                    zip_at_start=voter.address.zip_code,
                    precinct_id=voter.precinct_id,
                )
                for voter in voters
            ]
            if rows:
                ElectionEligibility.objects.bulk_create(rows, ignore_conflicts=True)
            count = ElectionEligibility.objects.filter(election_id=eid).count()
            EligibilitySnapshot.objects.create(
                election_id=eid, taken_at=now, voter_count=count
            )
            AuditEvent.log(
                action=AuditAction.ELIGIBILITY_SNAPSHOT_TAKEN,
                actor_user_id=actor_user_id,
                table_name="election",
                row_id=eid,
                result_count=count,
                summary=f"eligible voters: {count}",
            )
            taken += 1
    return taken


def list_elections(
    status: str | None = None,
    polling_date: date | None = None,
    title: str | None = None,
    *,
    central_date: bool = True,
) -> list[Election]:
    """Return elections matching optional filters, newest first."""
    qs = Election.objects.all().order_by("-start_date", "name")
    if status:
        qs = qs.filter(election_status=status)
    if polling_date is not None:
        if central_date:
            midnight = datetime.combine(polling_date, time.min)
            qs = qs.filter(start_date__gte=central_to_utc(midnight))
            if polling_date < date.max:
                qs = qs.filter(
                    start_date__lt=central_to_utc(midnight + timedelta(days=1))
                )
        else:
            qs = qs.filter(start_date__date=polling_date)
    if title:
        qs = qs.filter(name__icontains=title)
    return list(qs)


def election_as_central_dict(election: Election) -> dict[str, Any]:
    """Serialize an election's UTC timestamps to America/Chicago form fields."""
    starts = utc_to_central(election.start_date)
    ends = utc_to_central(election.end_date)
    precinct_ids = sorted(
        ElectionPrecinct.objects.filter(election_id=election.election_id).values_list(
            "precinct_id", flat=True
        )
    )
    return {
        "election_id": election.election_id,
        "title": election.name,
        "polling_date": f"{starts:%Y-%m-%d}",
        "start_time": f"{starts:%H:%M}",
        "end_date": f"{ends:%Y-%m-%d}",
        "end_time": f"{ends:%H:%M}",
        "time_zone": CENTRAL_TIME_ZONE,
        "precinct_ids": [str(pid) for pid in precinct_ids],
    }


def create_election_setup(
    actor: Any,
    data: dict[str, Any],
    races: Sequence[dict[str, Any]] = (),
) -> Election:
    """Atomically create a Scheduled election, its precincts, nested races, and candidates."""
    actor_user_id = _require_actor(
        actor, frozenset({"Administrator"}), ElectionError
    )
    title, start_utc, end_utc, precinct_ids = _validate_election_payload(
        data, creating=True
    )
    if Election.objects.filter(name=title).exists():
        raise ElectionError({"title": DUPLICATE_ELECTION}, HTTPStatus.CONFLICT)
    try:
        with transaction.atomic():
            election = Election.objects.create(
                name=title,
                start_date=start_utc,
                end_date=end_utc,
                created_by_id=actor_user_id,
            )
            ElectionPrecinct.objects.bulk_create(
                [
                    ElectionPrecinct(
                        election_id=election.election_id, precinct_id=pid
                    )
                    for pid in precinct_ids
                ]
            )
            refresh_election_statuses(election.election_id)
            election.refresh_from_db()
            AuditEvent.log(
                action=AuditAction.ELECTION_CREATED,
                actor_user_id=actor_user_id,
                table_name="election",
                row_id=election.election_id,
                summary=(
                    f"title={title}; "
                    f"precincts={','.join(map(str, precinct_ids))}"
                ),
            )
            if races:
                _save_setup_races(
                    election.election_id,
                    races,
                    actor_user_id,
                    set(precinct_ids),
                    adding=True,
                )
    except IntegrityError as exc:
        raise ElectionError(
            {"save": "Unable to save election due to conflicting data."},
            HTTPStatus.CONFLICT,
        ) from exc
    return election


def update_election_setup(
    actor: Any,
    election_id: int,
    data: dict[str, Any],
    races: Sequence[dict[str, Any]] = (),
) -> tuple[Election, bool]:
    """Atomically update an election, participating precincts, nested races, and candidates."""
    actor_user_id = _require_actor(
        actor, frozenset({"Administrator"}), ElectionError
    )
    eid = _positive_int(election_id, "save", "This election no longer exists")
    title, start_utc, end_utc, precinct_ids = _validate_election_payload(
        data, creating=False
    )
    if Election.objects.filter(name=title).exclude(election_id=eid).exists():
        raise ElectionError({"title": DUPLICATE_ELECTION}, HTTPStatus.CONFLICT)

    try:
        with transaction.atomic():
            previous = _require_editable_election(eid, verb="edited")
            before_pids = sorted(
                ElectionPrecinct.objects.filter(election_id=eid).values_list(
                    "precinct_id", flat=True
                )
            )
            changes: list[str] = []
            if previous.name != title:
                changes.append(f"title: {previous.name} -> {title}")
                previous.name = title
            if previous.start_date != start_utc:
                changes.append(f"start: {previous.start_date} -> {start_utc}")
                previous.start_date = start_utc
            if previous.end_date != end_utc:
                changes.append(f"end: {previous.end_date} -> {end_utc}")
                previous.end_date = end_utc
            if before_pids != precinct_ids:
                changes.append(
                    f"precincts: {','.join(map(str, before_pids)) or 'none'} -> {','.join(map(str, precinct_ids)) or 'none'}"
                )

            if changes and _retained_ballot_exists(eid):
                now = timezone.now()
                if previous.start_date <= now:
                    raise ElectionError(
                        {"save": "Ballot sources are frozen after the election starts"},
                        HTTPStatus.CONFLICT,
                    )
                if start_utc <= now:
                    raise ElectionError(
                        {
                            "save": "An election with retained ballots must start in the future"
                        },
                        HTTPStatus.CONFLICT,
                    )

            changed = bool(changes)
            if changes:
                previous.save()
                removed = sorted(set(before_pids) - set(precinct_ids))
                for pid in removed:
                    if _retained_ballot_exists(eid, precinct_id=pid):
                        raise ElectionError(
                            {
                                "precinct_ids": "This participation has a retained ballot and cannot be changed"
                            },
                            HTTPStatus.CONFLICT,
                        )
                if removed:
                    ElectionPrecinct.objects.filter(
                        election_id=eid, precinct_id__in=removed
                    ).delete()
                added_pids = sorted(set(precinct_ids) - set(before_pids))
                if added_pids:
                    ElectionPrecinct.objects.bulk_create(
                        [
                            ElectionPrecinct(election_id=eid, precinct_id=pid)
                            for pid in added_pids
                        ]
                    )
                refresh_election_statuses(eid)
                AuditEvent.log(
                    action=AuditAction.ELECTION_UPDATED,
                    actor_user_id=actor_user_id,
                    table_name="election",
                    row_id=eid,
                    summary="; ".join(changes),
                )

            if races:
                changed |= _save_setup_races(
                    eid, races, actor_user_id, set(precinct_ids), adding=False
                )
    except IntegrityError as exc:
        raise ElectionError(
            {"save": "Unable to update election due to conflicting data."},
            HTTPStatus.CONFLICT,
        ) from exc

    previous.refresh_from_db()
    return previous, changed


def delete_blocker(kind: str, record_id: int) -> str | None:
    """Return a human-readable blocker if an election, race, or candidate cannot be deleted."""
    election_id: int | None = None
    if kind == "elections":
        election_id = record_id
    elif kind == "races":
        election_id = (
            Race.objects.filter(race_id=record_id)
            .values_list("election_id", flat=True)
            .first()
        )
    else:
        election_id = (
            Candidate.objects.filter(candidate_id=record_id)
            .values_list("race__election_id", flat=True)
            .first()
        )
    if election_id is None:
        return None
    election = Election.objects.filter(election_id=election_id).first()
    if election is None:
        return None
    if election.election_status != ElectionStatus.SCHEDULED:
        return "This election has opened and can no longer be deleted."
    if kind == "elections" and _retained_ballot_exists(election_id):
        return "This election has retained ballots and can't be deleted."
    return None


def delete_election(actor: Any, election_id: int) -> str:
    """Atomically delete an editable election with no retained ballots."""
    return delete_record(actor, "elections", election_id)


def delete_race(actor: Any, race_id: int) -> str:
    """Atomically delete a race from an editable election."""
    return delete_record(actor, "races", race_id)


def delete_candidate(actor: Any, candidate_id: int) -> str:
    """Atomically delete a candidate and recompute its race's unopposed flag."""
    return delete_record(actor, "candidates", candidate_id)


def delete_record(actor: Any, kind: str, record_id: int) -> str:
    """Delete an election, race, or candidate atomically and log an AuditEvent."""
    actor_user_id = _require_actor(
        actor, frozenset({"Administrator"}), ElectionError
    )
    if kind not in ("elections", "races", "candidates"):
        raise ElectionError(
            {"save": "Select a supported election section."}, HTTPStatus.BAD_REQUEST
        )
    rid = _positive_int(record_id, "save", "Invalid record identifier.")

    with transaction.atomic():
        if kind == "elections":
            election = _require_editable_election(rid, verb="deleted")
            if _retained_ballot_exists(rid):
                raise ElectionError(
                    {"save": "This election has retained ballots and cannot be deleted"},
                    HTTPStatus.CONFLICT,
                )
            pids = sorted(
                ElectionPrecinct.objects.filter(election_id=rid).values_list(
                    "precinct_id", flat=True
                )
            )
            name = election.name
            election.delete()
            AuditEvent.log(
                action=AuditAction.ELECTION_DELETED,
                actor_user_id=actor_user_id,
                table_name="election",
                row_id=rid,
                summary=f"title={name}; precincts={','.join(map(str, pids))}",
            )
            return name

        if kind == "races":
            race = Race.objects.filter(race_id=rid).first()
            if race is None:
                raise ElectionError(
                    {"save": "This race no longer exists"}, HTTPStatus.NOT_FOUND
                )
            _require_editable_election(race.election_id, verb="deleted")
            locked_race = Race.objects.select_for_update().filter(race_id=rid).first()
            if locked_race is None:
                raise ElectionError(
                    {"save": "This race no longer exists"}, HTTPStatus.NOT_FOUND
                )
            name = locked_race.name
            eid = locked_race.election_id
            locked_race.delete()
            AuditEvent.log(
                action=AuditAction.RACE_DELETED,
                actor_user_id=actor_user_id,
                table_name="race",
                row_id=rid,
                summary=f"title={name}; election_id={eid}",
            )
            return name

        candidate = Candidate.objects.select_related("race").filter(
            candidate_id=rid
        ).first()
        if candidate is None:
            raise ElectionError(
                {"save": "This candidate no longer exists"}, HTTPStatus.NOT_FOUND
            )
        _require_editable_election(candidate.race.election_id, verb="deleted")
        locked_cand = (
            Candidate.objects.select_for_update()
            .select_related("race")
            .filter(candidate_id=rid)
            .first()
        )
        if locked_cand is None:
            raise ElectionError(
                {"save": "This candidate no longer exists"}, HTTPStatus.NOT_FOUND
            )
        race = Race.objects.select_for_update().get(race_id=locked_cand.race_id)
        name = locked_cand.name
        locked_cand.delete()
        _sync_race_unopposed(race)
        AuditEvent.log(
            action=AuditAction.CANDIDATE_DELETED,
            actor_user_id=actor_user_id,
            table_name="candidate",
            row_id=rid,
            summary=f"name={name}; race_id={race.race_id}",
        )
        return name


def _require_ballot_pair(
    actor: Any,
    election_id: int,
    precinct_id: int,
    *,
    admin_only: bool = False,
) -> tuple[int, Election]:
    allowed = (
        frozenset({"Administrator"})
        if admin_only
        else frozenset({"Administrator", "Poll Manager"})
    )
    actor_user_id = _require_actor(actor, allowed, BallotError)
    eid = _positive_int(
        election_id,
        "election_id",
        "Enter a valid election or precinct ID.",
        BallotError,
    )
    pid = _positive_int(
        precinct_id,
        "precinct_id",
        "Enter a valid election or precinct ID.",
        BallotError,
    )
    election = Election.objects.select_for_update().filter(election_id=eid).first()
    if election is None:
        raise BallotError({"election_id": "Election does not exist"}, HTTPStatus.NOT_FOUND)
    if not ElectionPrecinct.objects.filter(election_id=eid, precinct_id=pid).exists():
        raise BallotError(
            {"precinct_id": "Precinct does not participate in this election"},
            HTTPStatus.BAD_REQUEST,
        )
    if actor.role == "Poll Manager":
        assigned_pid = (
            ManagerAssignment.objects.filter(election_id=eid, manager_id=actor_user_id)
            .values_list("precinct_id", flat=True)
            .first()
        )
        effective_pid = assigned_pid if assigned_pid is not None else actor.precinct_id
        if effective_pid != pid:
            raise BallotError(
                {"access": "Access denied for this precinct"}, HTTPStatus.FORBIDDEN
            )
    return actor_user_id, election


def generate_ballot(actor: Any, election_id: int, precinct_id: int) -> Ballot:
    """Admin-only ballot creation before election.start_date for participating precincts."""
    with transaction.atomic():
        _actor_user_id, election = _require_ballot_pair(
            actor, election_id, precinct_id, admin_only=True
        )
        if timezone.now() >= election.start_date:
            raise BallotError(
                {"ballot": "Create the ballot before the election starts"},
                HTTPStatus.CONFLICT,
            )
        if (
            Ballot.objects.select_for_update()
            .filter(election_id=election_id, precinct_id=precinct_id)
            .exists()
        ):
            raise BallotError(
                {"ballot": "Ballot already exists for this precinct"},
                HTTPStatus.CONFLICT,
            )
        return Ballot.objects.create(election_id=election_id, precinct_id=precinct_id)


def activate_ballot(
    actor: Any,
    election_id: int,
    precinct_id: int,
    start: datetime | str,
    end: datetime | str,
    tz_name: str = "UTC",
) -> Ballot:
    """Open a precinct ballot within the election window and record BALLOT_ACTIVATED."""
    if tz_name not in ("UTC", CENTRAL_TIME_ZONE):
        raise BallotError(
            {"time_zone": "Select a supported time zone"}, HTTPStatus.BAD_REQUEST
        )
    start_utc = _parse_datetime_input(start, tz_name, "activation_start", BallotError)
    end_utc = _parse_datetime_input(end, tz_name, "activation_end", BallotError)
    if start_utc >= end_utc:
        raise BallotError(
            {"activation_end": "Activation end must be after start"},
            HTTPStatus.BAD_REQUEST,
        )

    with transaction.atomic():
        actor_user_id, election = _require_ballot_pair(
            actor, election_id, precinct_id
        )
        if start_utc < election.start_date or end_utc > election.end_date:
            raise BallotError(
                {"activation_start": "Activation must stay inside the election window"},
                HTTPStatus.BAD_REQUEST,
            )
        ballot = (
            Ballot.objects.select_for_update()
            .filter(election_id=election_id, precinct_id=precinct_id)
            .first()
        )
        if ballot is None:
            raise BallotError({"ballot": "Ballot not found"}, HTTPStatus.NOT_FOUND)
        ballot.activation_start = start_utc
        ballot.activation_end = end_utc
        ballot.save(update_fields=["activation_start", "activation_end"])
        AuditEvent.log(
            action=AuditAction.BALLOT_ACTIVATED,
            actor_user_id=actor_user_id,
            table_name="ballot",
            row_id=ballot.ballot_id,
            summary=(
                f"election_id: {election_id}, precinct_id: {precinct_id}, "
                f"window: {start_utc.isoformat()} -> {end_utc.isoformat()} UTC"
            ),
        )
        return ballot


def deactivate_ballot(actor: Any, election_id: int, precinct_id: int) -> Ballot:
    """Clear a precinct ballot's activation window and record BALLOT_DEACTIVATED."""
    with transaction.atomic():
        actor_user_id, _election = _require_ballot_pair(
            actor, election_id, precinct_id
        )
        ballot = (
            Ballot.objects.select_for_update()
            .filter(election_id=election_id, precinct_id=precinct_id)
            .first()
        )
        if ballot is None:
            raise BallotError({"ballot": "Ballot not found"}, HTTPStatus.NOT_FOUND)
        ballot.activation_start = None
        ballot.activation_end = None
        ballot.save(update_fields=["activation_start", "activation_end"])
        AuditEvent.log(
            action=AuditAction.BALLOT_DEACTIVATED,
            actor_user_id=actor_user_id,
            table_name="ballot",
            row_id=ballot.ballot_id,
            summary=f"election_id: {election_id}, precinct_id: {precinct_id}",
        )
        return ballot


def ballot_races_for_pair(election_id: int, precinct_id: int) -> list[Race]:
    """Return races assigned to an election/precinct pair with ordered candidates."""
    return list(
        Race.objects.filter(
            election_id=election_id,
            race_applicabilities__election_id=election_id,
            race_applicabilities__precinct_id=precinct_id,
        )
        .prefetch_related(
            Prefetch(
                "candidates",
                queryset=Candidate.objects.order_by("display_order", "candidate_id"),
            )
        )
        .order_by("display_order", "race_id")
        .distinct()
    )


def release_blocker(race_id: int) -> str | None:
    """Return a blocker message if race results cannot yet be released."""
    race = Race.objects.select_related("election").filter(race_id=race_id).first()
    if race is None:
        return None
    if race.election.end_date > timezone.now():
        return "Results can be released once the election closes."
    if AuditEvent.objects.filter(
        action=AuditAction.RACE_RESULTS_RELEASED,
        table_name="race",
        row_id=race_id,
    ).exists():
        return RACE_ALREADY_RELEASED
    return None


def release_race_results(actor: Any, race_id: int) -> int:
    """Atomically claim a race release and email vote counts to eligible voters."""
    actor_user_id = _require_actor(
        actor, frozenset({"Administrator"}), ElectionError
    )
    rid = _positive_int(race_id, "race_id", "Select an existing race to release.")

    with transaction.atomic():
        race = (
            Race.objects.select_for_update()
            .select_related("election")
            .filter(race_id=rid)
            .first()
        )
        if race is None:
            raise ElectionError(
                {"save": "This race no longer exists."}, HTTPStatus.NOT_FOUND
            )
        if race.election.end_date > timezone.now():
            raise ElectionError(
                {"save": "Results can be released once the election closes."},
                HTTPStatus.CONFLICT,
            )
        if AuditEvent.objects.filter(
            action=AuditAction.RACE_RESULTS_RELEASED,
            table_name="race",
            row_id=rid,
        ).exists():
            raise ElectionError(
                {"save": RACE_ALREADY_RELEASED}, HTTPStatus.CONFLICT
            )
        AuditEvent.log(
            action=AuditAction.RACE_RESULTS_RELEASED,
            actor_user_id=actor_user_id,
            table_name="race",
            row_id=rid,
            summary=f"title={race.name}; election_id={race.election_id}",
        )

    candidates = sorted(
        Candidate.objects.filter(race_id=rid),
        key=lambda cand: cand.name.lower(),
    )
    results_text = "\n".join(f"{c.name}: {c.vote_count} votes" for c in candidates)
    body = f"Results for the {race.name} race:\n\n{results_text}"

    emails = (
        ElectionEligibility.objects.filter(election_id=race.election_id)
        .select_related("user")
        .values_list("user__email", flat=True)
    )
    sent = 0
    for email in emails:
        if email and send_email_safe(email, "Election Results", body):
            sent += 1
    return sent
