"""Election setup service (S3-UC02): elections, races and candidates.

Writes take the raw session_token and check the actor themselves.
Expect ElectionValidationError (400/404/409), PermissionError, or anything else (503).
"""

from dataclasses import replace
from datetime import date, datetime, timezone
from http import HTTPStatus

from models.elections.election import ELECTION_STATUS_CLOSED
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, select

from models.auditing.audit import Audit
from models.auditing.audit_action import AuditAction
from models.auditing.election_audit import record_election
from models.elections.guards import database_utc_now, lock_source_election
from models.dbservice import DBService
from models.elections import (
    ELECTION_EDITABLE_STATUSES,
    ELECTION_MANAGE_ROLES,
    Candidate,
    CandidateInput,
    Election,
    ElectionInput,
    ElectionPrecinct,
    ElectionValidationError,
    Race,
    RaceApplicability,
    RaceInput,
)
from models.elections.errors import RaceSetupInput, election_error, validation_error
from models.geographic import City, Constituency, County, Precinct, State
from services.security.electionValidation import (
    check_candidate_input,
    check_election_input,
    check_race_input,
    parsed_time,
    valid_record_id,
)
from services.security.submissionValidation import parsed_date
from services.timezones import CENTRAL_TIME_ZONE, central_to_utc

DUPLICATE_ELECTION = "An election with this title already exists"
DUPLICATE_RACE = "A race with this title already exists in this election"
DUPLICATE_CANDIDATE = "A candidate with this name already exists in this race"
MISSING_PRECINCTS = "Select precincts from the list"


# raises all the problems at once, a duplicate makes it a 409
def _raise_problems(errors: dict[str, str], duplicate: bool) -> None:
    if errors:
        raise ElectionValidationError(
            errors, HTTPStatus.CONFLICT if duplicate else HTTPStatus.BAD_REQUEST
        )


# makes sure they're a logged in admin, gives back their id
def _resolve_manager(session_token: str | None) -> int:
    return Audit.resolve_actor(
        session_token, allowed_roles=tuple(sorted(ELECTION_MANAGE_ROLES))
    )


# Election form values become UTC before reaching the models.
def _polling_window(clean: ElectionInput) -> tuple[datetime, datetime]:
    polling_day = parsed_date(clean.polling_date)
    closing_day = parsed_date(clean.end_date) if clean.end_date else polling_day
    starts = parsed_time(clean.start_time)
    ends = parsed_time(clean.end_time)
    if polling_day is None or closing_day is None or starts is None or ends is None:
        raise ValueError("A checked election input is required")
    start = datetime.combine(polling_day, starts)
    end = datetime.combine(closing_day, ends)
    if clean.time_zone == CENTRAL_TIME_ZONE:
        return central_to_utc(start), central_to_utc(end)
    return start, end


# precinct ids as sorted unique numbers
def _precinct_numbers(clean_ids: tuple[str, ...]) -> list[int]:
    return sorted({int(value) for value in clean_ids})


# problem if any picked precinct doesn't exist
def _missing_precinct_problem(precinct_ids: list[int]) -> str | None:
    existing = {precinct.precinct_id for precinct in Precinct.get_all()}
    if any(number not in existing for number in precinct_ids):
        return MISSING_PRECINCTS
    return None


# problem if any picked precinct isn't in the election
def _outside_election_problem(election_id: int, precinct_ids: list[int]) -> str | None:
    taking_part = set(ElectionPrecinct.precinct_ids_for_election(election_id))
    if any(number not in taking_part for number in precinct_ids):
        return "Pick precincts that take part in this election"
    return None


# audit line for a precinct change, None if nothing changed
def _precinct_change(before: list[int], after: list[int]) -> str | None:
    if before == after:
        return None
    joined_before = ",".join(str(number) for number in before) or "none"
    joined_after = ",".join(str(number) for number in after) or "none"
    return f"precincts: {joined_before} -> {joined_after}"


# ---------------------------------------------------------------------------
# elections
# ---------------------------------------------------------------------------


# elections list, newest first, filters are optional
def list_elections(
    status: str | None = None,
    polling_date: date | None = None,
    title: str | None = None,
    *,
    central_date: bool = False,
) -> list[Election]:
    return Election.get_filtered(status, polling_date, title, central_date=central_date)


# one election, None if it's gone
def get_election(election_id: int) -> Election | None:
    return Election.get_by_id(election_id)


# precinct ids in an election
def election_precinct_ids(election_id: int) -> list[int]:
    return ElectionPrecinct.precinct_ids_for_election(election_id)


# adds a Scheduled election + its precincts + audit; 409 on duplicate title
def create_election(data: ElectionInput, session_token: str | None) -> Election:
    actor_user_id = _resolve_manager(session_token)
    clean, errors = check_election_input(data)
    duplicate = False
    if "title" not in errors and Election.get_by_name(clean.title) is not None:
        errors["title"] = DUPLICATE_ELECTION
        duplicate = True
    precinct_ids: list[int] = []
    if "precinct_ids" not in errors:
        precinct_ids = _precinct_numbers(clean.precinct_ids)
        problem = _missing_precinct_problem(precinct_ids)
        if problem is not None:
            errors["precinct_ids"] = problem
    _raise_problems(errors, duplicate)
    starts, ends = _polling_window(clean)
    try:
        with DBService.transaction():
            election = Election.create(
                name=clean.title,
                start_date=starts,
                end_date=ends,
                created_by=actor_user_id,
            )
            for precinct_id in precinct_ids:
                ElectionPrecinct.create(
                    election_id=election.election_id, precinct_id=precinct_id
                )
            record_election(
                actor_user_id=actor_user_id,
                action=AuditAction.ELECTION_CREATED,
                table_name="election",
                row_id=election.election_id,
                summary=(
                    f"title={clean.title}; "
                    f"precincts={','.join(str(number) for number in precinct_ids)}"
                ),
            )
    except IntegrityError as error:
        election_error(
            error, {"title": DUPLICATE_ELECTION}, {"precinct_ids": MISSING_PRECINCTS}
        )
    except ValueError as error:
        raise validation_error(error) from None
    return election


def create_election_setup(
    data: ElectionInput, races: list[RaceSetupInput], session_token: str | None
) -> Election:
    """Save the election and its children, including their audit events, together."""
    if not races:
        return create_election(data, session_token)

    with DBService.transaction():
        election = create_election(data, session_token)
        _save_setup_races(election.election_id, races, session_token, adding=True)
        return election


def update_election_setup(
    election_id: int,
    data: ElectionInput,
    races: list[RaceSetupInput],
    session_token: str | None,
) -> tuple[Election, bool]:
    if not races:
        return update_election(election_id, data, session_token)

    with DBService.transaction():
        election, changed = update_election(election_id, data, session_token)
        added = _save_setup_races(election_id, races, session_token)
        return election, changed or added


def _save_setup_races(
    election_id: int,
    races: list[RaceSetupInput],
    session_token: str | None,
    *,
    adding: bool = False,
) -> bool:
    changed = False
    for race_index, setup in enumerate(races):
        race_path = f"races.{race_index}"
        try:
            if setup.existing_race_id:
                race = (
                    get_race(int(setup.existing_race_id))
                    if not adding and valid_record_id(setup.existing_race_id)
                    else None
                )
                if race is None or race.election_id != election_id:
                    raise ElectionValidationError(
                        {"save": "Select a race in this election"}
                    )
                if setup.race is not None:
                    _, updated = update_race(
                        race.race_id,
                        setup.race,
                        session_token,
                    )
                    changed |= updated
            else:
                race = create_race(
                    replace(setup.race or RaceInput(), election_id=str(election_id)),
                    session_token,
                )
                changed = True
        except ElectionValidationError as error:
            raise _setup_error(race_path, error) from None
        for candidate_index, candidate in enumerate(setup.candidates):
            try:
                if candidate.existing_candidate_id:
                    candidate_id = candidate.existing_candidate_id
                    existing = (
                        get_candidate(int(candidate_id))
                        if setup.existing_race_id and valid_record_id(candidate_id)
                        else None
                    )
                    if existing is None or existing.race_id != race.race_id:
                        raise ElectionValidationError(
                            {"save": "Select a candidate in this race"}
                        )
                    _, updated = update_candidate(
                        existing.candidate_id, candidate, session_token
                    )
                    changed |= updated
                else:
                    create_candidate(
                        replace(candidate, race_id=str(race.race_id)), session_token
                    )
                    changed = True
            except ElectionValidationError as error:
                raise _setup_error(
                    f"{race_path}.candidates.{candidate_index}", error
                ) from None
    return changed


def _setup_error(path: str, error: ElectionValidationError) -> ElectionValidationError:
    return ElectionValidationError(
        {f"{path}.{key}": value for key, value in error.errors.items()}, error.status
    )


# edits an election like create; gone is a 404, opened is a 409
def update_election(
    election_id: int, data: ElectionInput, session_token: str | None
) -> tuple[Election, bool]:
    actor_user_id = _resolve_manager(session_token)
    clean, errors = check_election_input(data, creating=False)
    existing = Election.get_by_id(election_id)
    if existing is None:
        _raise_problems(errors, False)
        raise ElectionValidationError(
            {"save": "This election no longer exists"}, HTTPStatus.NOT_FOUND
        )
    if existing.election_status not in ELECTION_EDITABLE_STATUSES:
        raise ElectionValidationError(
            {"save": "This election has opened and can no longer be edited"},
            HTTPStatus.CONFLICT,
        )
    duplicate = False
    if "title" not in errors:
        other = Election.get_by_name(clean.title)
        if other is not None and other.election_id != election_id:
            errors["title"] = DUPLICATE_ELECTION
            duplicate = True
    precinct_ids: list[int] = []
    if "precinct_ids" not in errors:
        precinct_ids = _precinct_numbers(clean.precinct_ids)
        problem = _missing_precinct_problem(precinct_ids)
        if problem is not None:
            errors["precinct_ids"] = problem
    _raise_problems(errors, duplicate)
    starts, ends = _polling_window(clean)
    try:
        with DBService.transaction():
            previous = _lock_editable_election(election_id, actor_user_id)
            before = ElectionPrecinct.precinct_ids_for_election(election_id)
            changes = []
            fields: dict[str, object] = {}
            if previous.name != clean.title:
                changes.append(f"title: {previous.name} -> {clean.title}")
                fields["name"] = clean.title
            if previous.start_date != starts:
                changes.append(f"start: {previous.start_date} -> {starts}")
                fields["start_date"] = starts
            if previous.end_date != ends:
                changes.append(f"end: {previous.end_date} -> {ends}")
                fields["end_date"] = ends
            precinct_change = _precinct_change(before, precinct_ids)
            if precinct_change is not None:
                changes.append(precinct_change)
            if not changes:
                return previous, False
            if fields:
                previous.update(**fields)
            for precinct_id in sorted(set(before) - set(precinct_ids)):
                ElectionPrecinct(
                    election_id=election_id, precinct_id=precinct_id
                ).remove()
            for precinct_id in sorted(set(precinct_ids) - set(before)):
                ElectionPrecinct.create(
                    election_id=election_id, precinct_id=precinct_id
                )
            record_election(
                actor_user_id=actor_user_id,
                action=AuditAction.ELECTION_UPDATED,
                table_name="election",
                row_id=election_id,
                summary="; ".join(changes),
            )
    except IntegrityError as error:
        election_error(
            error, {"title": DUPLICATE_ELECTION}, {"precinct_ids": MISSING_PRECINCTS}
        )
    except ValueError as error:
        raise validation_error(error) from None
    saved = Election.get_by_id(election_id)
    assert saved is not None
    return saved, True


# the 409 for an opened election, verb is what they tried to do
def _opened_error(verb: str) -> ElectionValidationError:
    return ElectionValidationError(
        {"save": f"This election has opened and can no longer be {verb}"},
        HTTPStatus.CONFLICT,
    )


# locks the election + admin in the caller's transaction; gone is a 404, opened a 409
def _lock_editable_election(
    election_id: int, actor_user_id: int, verb: str = "edited"
) -> Election:
    try:
        election = lock_source_election(election_id, actor_user_id)
    except ValueError:
        raise ElectionValidationError(
            {"save": "This election no longer exists"}, HTTPStatus.NOT_FOUND
        ) from None
    if election.election_status not in ELECTION_EDITABLE_STATUSES:
        raise _opened_error(verb)
    return election


# city id -> label like "Iowa City (Johnson, IA)"
def _city_labels(*, full_state_name: bool = False) -> dict[int, str]:
    states = {state.state_id: state for state in State.get_all()}
    counties = {county.county_id: county for county in County.get_all()}
    labels: dict[int, str] = {}
    for city in City.get_all():
        county = counties.get(city.county_id)
        if county is None:
            labels[city.city_id] = city.city_name
            continue
        state = states.get(county.state_id)
        county_label = county.county_name
        if state is not None:
            state_label = state.state_code
            if full_state_name:
                state_label = f"{state.state_name} ({state.state_code})"
            county_label = f"{county_label}, {state_label}"
        labels[city.city_id] = f"{city.city_name} ({county_label})"
    return labels


def precinct_groups() -> dict[str, list[tuple[int, str]]]:
    cities = _city_labels(full_state_name=True)
    groups: dict[str, list[tuple[int, str]]] = {}
    for precinct in Precinct.get_all():
        geography = cities.get(precinct.city_id, "Other precincts")
        groups.setdefault(geography, []).append(
            (precinct.precinct_id, precinct.precinct_name)
        )
    return groups


# ---------------------------------------------------------------------------
# electoral races
# ---------------------------------------------------------------------------


# races list, A to Z, filters are optional
def list_races(
    election_id: int | None = None, office_name: str | None = None
) -> list[Race]:
    return Race.get_filtered(election_id, office_name)


# one race, None if it's gone
def get_race(race_id: int) -> Race | None:
    return Race.get_by_id(race_id)


# precinct ids where a race is voted on
def race_precinct_ids(race: Race) -> list[int]:
    return RaceApplicability.precinct_ids_for_race(race.election_id, race.race_id)


# problem with the race's election, blamed on one field
def _race_election_problem(election_id: int, field: str) -> dict[str, str]:
    election = Election.get_by_id(election_id)
    if election is None:
        return {field: "Select an existing election"}
    if election.election_status not in ELECTION_EDITABLE_STATUSES:
        return {field: "This election has opened and can no longer be changed"}
    return {}


# adds a race + its precincts + audit; election must be editable, title unique
def create_race(data: RaceInput, session_token: str | None) -> Race:
    actor_user_id = _resolve_manager(session_token)
    clean, errors = check_race_input(data)
    duplicate = False
    if "election_id" not in errors:
        election_id = int(clean.election_id)
        errors.update(_race_election_problem(election_id, "election_id"))
        if "election_id" not in errors:
            if (
                "race_title" not in errors
                and Race.get_by_name(election_id, clean.race_title) is not None
            ):
                errors["race_title"] = DUPLICATE_RACE
                duplicate = True
            if "precinct_ids" not in errors:
                problem = _outside_election_problem(
                    election_id, _precinct_numbers(clean.precinct_ids)
                )
                if problem is not None:
                    errors["precinct_ids"] = problem
    if (
        "constituency_id" not in errors
        and Constituency.get_by_id(int(clean.constituency_id)) is None
    ):
        errors["constituency_id"] = "Select an existing constituency"
    _raise_problems(errors, duplicate)
    election_id = int(clean.election_id)
    precinct_ids = _precinct_numbers(clean.precinct_ids)
    try:
        with DBService.transaction():
            race = Race.create(
                actor_user_id=actor_user_id,
                election_id=election_id,
                name=clean.race_title,
                office_name=clean.office_name,
                constituency_id=int(clean.constituency_id),
                term_length_years=int(clean.term_length),
            )
            for precinct_id in precinct_ids:
                RaceApplicability.create(
                    actor_user_id=actor_user_id,
                    election_id=election_id,
                    precinct_id=precinct_id,
                    race_id=race.race_id,
                )
            record_election(
                actor_user_id=actor_user_id,
                action=AuditAction.RACE_CREATED,
                table_name="race",
                row_id=race.race_id,
                summary=(
                    f"title={clean.race_title}; election_id={election_id}; "
                    f"precincts={','.join(str(number) for number in precinct_ids)}"
                ),
            )
    except IntegrityError as error:
        election_error(
            error,
            {"race_title": DUPLICATE_RACE},
            {"save": "Select an election, constituency and precincts from the lists"},
        )
    except ValueError as error:
        raise validation_error(error) from None
    return race


# edits a race like create; gone is a 404, moving it is a 400
def update_race(
    race_id: int, data: RaceInput, session_token: str | None
) -> tuple[Race, bool]:
    actor_user_id = _resolve_manager(session_token)
    clean, errors = check_race_input(data, creating=False)
    existing = Race.get_by_id(race_id)
    if existing is None:
        _raise_problems(errors, False)
        raise ElectionValidationError(
            {"save": "This race no longer exists"}, HTTPStatus.NOT_FOUND
        )
    if clean.election_id and clean.election_id != str(existing.election_id):
        errors["election_id"] = "A race cannot be moved to another election"
    if clean.constituency_id and clean.constituency_id != str(existing.constituency_id):
        errors["constituency_id"] = "A race cannot be moved to another constituency"
    errors.update(_race_election_problem(existing.election_id, "save"))
    duplicate = False
    if "race_title" not in errors:
        other = Race.get_by_name(existing.election_id, clean.race_title)
        if other is not None and other.race_id != race_id:
            errors["race_title"] = DUPLICATE_RACE
            duplicate = True
    precinct_ids: list[int] = []
    if "precinct_ids" not in errors:
        precinct_ids = _precinct_numbers(clean.precinct_ids)
        problem = _outside_election_problem(existing.election_id, precinct_ids)
        if problem is not None:
            errors["precinct_ids"] = problem
    _raise_problems(errors, duplicate)
    election_id = existing.election_id
    try:
        with DBService.transaction():
            _lock_editable_election(election_id, actor_user_id)
            try:
                previous = Race.require_by_id(race_id, lock=True)
            except ValueError:
                raise ElectionValidationError(
                    {"save": "This race no longer exists"}, HTTPStatus.NOT_FOUND
                ) from None
            before = RaceApplicability.precinct_ids_for_race(election_id, race_id)
            changes = []
            fields: dict[str, object] = {}
            if previous.office_name != clean.office_name:
                changes.append(f"office: {previous.office_name} -> {clean.office_name}")
                fields["office_name"] = clean.office_name
            if previous.name != clean.race_title:
                changes.append(f"title: {previous.name} -> {clean.race_title}")
                fields["name"] = clean.race_title
            term = int(clean.term_length)
            if previous.term_length_years != term:
                changes.append(f"term: {previous.term_length_years} -> {term}")
                fields["term_length_years"] = term
            precinct_change = _precinct_change(before, precinct_ids)
            if precinct_change is not None:
                changes.append(precinct_change)
            if not changes:
                return previous, False
            if fields:
                Race.update(race_id, actor_user_id=actor_user_id, **fields)
            for precinct_id in sorted(set(before) - set(precinct_ids)):
                RaceApplicability.remove(
                    actor_user_id=actor_user_id,
                    election_id=election_id,
                    precinct_id=precinct_id,
                    race_id=race_id,
                )
            for precinct_id in sorted(set(precinct_ids) - set(before)):
                RaceApplicability.create(
                    actor_user_id=actor_user_id,
                    election_id=election_id,
                    precinct_id=precinct_id,
                    race_id=race_id,
                )
            record_election(
                actor_user_id=actor_user_id,
                action=AuditAction.RACE_UPDATED,
                table_name="race",
                row_id=race_id,
                summary="; ".join(changes),
            )
    except IntegrityError as error:
        election_error(
            error,
            {"race_title": DUPLICATE_RACE},
            {"precinct_ids": MISSING_PRECINCTS},
        )
    except ValueError as error:
        raise validation_error(error) from None
    saved = Race.get_by_id(race_id)
    assert saved is not None
    return saved, True


# constituency dropdown choices, labeled with their city
def constituency_choices() -> list[tuple[int, str]]:
    cities = _city_labels()
    choices = []
    for constituency in Constituency.get_all():
        city_label = cities.get(constituency.city_id, "")
        label = (
            f"{constituency.constituency_name} - {city_label}"
            if city_label
            else constituency.constituency_name
        )
        choices.append((constituency.constituency_id, label))
    return choices


# ---------------------------------------------------------------------------
# candidate profiles
# ---------------------------------------------------------------------------


# candidates in a race, A to Z
def list_candidates(race_id: int) -> list[Candidate]:
    return sorted(Candidate.list_for_race_id(race_id), key=lambda row: row.name.lower())


# one candidate, None if they're gone
def get_candidate(candidate_id: int) -> Candidate | None:
    return Candidate.get_by_id(candidate_id)


# problem with the candidate's race, blamed on one field
def _candidate_race_problem(race_id: int, field: str) -> dict[str, str]:
    race = Race.get_by_id(race_id)
    if race is None:
        return {field: "Select an existing race"}
    return _race_election_problem(race.election_id, field)


# adds a candidate + audit; election must be editable, name unique in the race
def create_candidate(data: CandidateInput, session_token: str | None) -> Candidate:
    actor_user_id = _resolve_manager(session_token)
    clean, errors = check_candidate_input(data)
    duplicate = False
    if "race_id" not in errors:
        race_id = int(clean.race_id)
        errors.update(_candidate_race_problem(race_id, "race_id"))
        if (
            "race_id" not in errors
            and "full_name" not in errors
            and Candidate.get_by_name(race_id, clean.full_name) is not None
        ):
            errors["full_name"] = DUPLICATE_CANDIDATE
            duplicate = True
    _raise_problems(errors, duplicate)
    race_id = int(clean.race_id)
    try:
        with DBService.transaction():
            candidate = Candidate.create(
                actor_user_id=actor_user_id,
                race_id=race_id,
                name=clean.full_name,
                party_affiliation=clean.party_affiliation or None,
                biography=clean.biography or None,
                platform_summary=clean.platform_summary or None,
            )
            # unopposed follows the candidate count
            Race.update(
                race_id,
                actor_user_id=actor_user_id,
                unopposed=len(Candidate.list_for_race_id(race_id)) < 2,
            )
            record_election(
                actor_user_id=actor_user_id,
                action=AuditAction.CANDIDATE_CREATED,
                table_name="candidate",
                row_id=candidate.candidate_id,
                summary=f"name={clean.full_name}; race_id={race_id}",
            )
    except IntegrityError as error:
        election_error(
            error,
            {"full_name": DUPLICATE_CANDIDATE},
            {"race_id": "Select a race from the list"},
        )
    except ValueError as error:
        raise validation_error(error) from None
    return candidate


# edits a candidate like create; gone is a 404, moving them is a 400
def update_candidate(
    candidate_id: int, data: CandidateInput, session_token: str | None
) -> tuple[Candidate, bool]:
    actor_user_id = _resolve_manager(session_token)
    clean, errors = check_candidate_input(data, creating=False)
    existing = Candidate.get_by_id(candidate_id)
    if existing is None:
        _raise_problems(errors, False)
        raise ElectionValidationError(
            {"save": "This candidate no longer exists"}, HTTPStatus.NOT_FOUND
        )
    if clean.race_id and clean.race_id != str(existing.race_id):
        errors["race_id"] = "A candidate cannot be moved to another race"
    errors.update(_candidate_race_problem(existing.race_id, "save"))
    duplicate = False
    if "full_name" not in errors:
        other = Candidate.get_by_name(existing.race_id, clean.full_name)
        if other is not None and other.candidate_id != candidate_id:
            errors["full_name"] = DUPLICATE_CANDIDATE
            duplicate = True
    _raise_problems(errors, duplicate)
    race = Race.get_by_id(existing.race_id)
    assert race is not None
    try:
        with DBService.transaction():
            lock_source_election(race.election_id, actor_user_id)
            previous = Candidate.get_by_id(candidate_id, lock=True)
            if previous is None:
                raise ElectionValidationError(
                    {"save": "This candidate no longer exists"}, HTTPStatus.NOT_FOUND
                )
            fields: dict[str, object] = {
                "name": clean.full_name,
                "party_affiliation": clean.party_affiliation or None,
                "biography": clean.biography or None,
                "platform_summary": clean.platform_summary or None,
            }
            changes = []
            if previous.name != clean.full_name:
                changes.append(f"name: {previous.name} -> {clean.full_name}")
            for field, label in (
                ("party_affiliation", "party"),
                ("biography", "biography"),
                ("platform_summary", "platform"),
            ):
                if getattr(previous, field) != fields[field]:
                    changes.append(f"{label} changed")
            if not changes:
                return previous, False
            Candidate.update(candidate_id, actor_user_id=actor_user_id, **fields)
            record_election(
                actor_user_id=actor_user_id,
                action=AuditAction.CANDIDATE_UPDATED,
                table_name="candidate",
                row_id=candidate_id,
                summary="; ".join(changes),
            )
    except IntegrityError as error:
        election_error(error, {"full_name": DUPLICATE_CANDIDATE}, {})
    except ValueError as error:
        raise validation_error(error) from None
    saved = Candidate.get_by_id(candidate_id)
    assert saved is not None
    return saved, True


# ---------------------------------------------------------------------------
# deletion
# ---------------------------------------------------------------------------

# the kinds a delete page can name, same as the dashboard tabs
DELETE_KINDS = ("elections", "races", "candidates")


# the 404 for something already deleted
def _gone(noun: str) -> ElectionValidationError:
    return ElectionValidationError(
        {"save": f"This {noun} no longer exists"}, HTTPStatus.NOT_FOUND
    )


# name for the delete page, None if it's gone
def record_name(kind: str, record_id: int) -> str | None:
    record: Election | Race | Candidate | None
    if kind == "elections":
        record = Election.get_by_id(record_id)
    elif kind == "races":
        record = Race.get_by_id(record_id)
    else:
        record = Candidate.get_by_id(record_id)
    return record.name if record is not None else None


# why it can't be deleted, None if it can
# opened elections (and what's in them) are history
def delete_blocker(kind: str, record_id: int) -> str | None:
    election_id: int | None = None
    if kind == "elections":
        election_id = record_id
    elif kind == "races":
        race = Race.get_by_id(record_id)
        election_id = race.election_id if race is not None else None
    else:
        candidate = Candidate.get_by_id(record_id)
        race = Race.get_by_id(candidate.race_id) if candidate is not None else None
        election_id = race.election_id if race is not None else None
    election = Election.get_by_id(election_id) if election_id is not None else None
    if election is None:
        return None
    if election.election_status not in ELECTION_EDITABLE_STATUSES:
        return "This election has opened and can no longer be deleted."
    if kind == "elections" and Election.has_retained_ballot(record_id):
        return "This election has retained ballots and can't be deleted."
    return None


RACE_ALREADY_RELEASED = "This race's results were already released."


def _race_released(race_id: int) -> bool:
    return (
        DBService.execute(
            select(Audit.audit_id).where(
                col(Audit.action) == AuditAction.RACE_RESULTS_RELEASED.value,
                col(Audit.table_name) == "race",
                col(Audit.row_id) == race_id,
            )
        ).first()
        is not None
    )


def release_blocker(race_id: int) -> str | None:
    race = Race.get_by_id(race_id)
    election_id = race.election_id if race is not None else None
    election = Election.get_by_id(election_id) if election_id is not None else None
    if election is None:
        return None
    if election.end_date > database_utc_now():
        return "Results can be released once the election closes."
    if _race_released(race_id):
        return RACE_ALREADY_RELEASED
    return None


def claim_race_release(race_id: int, session_token: str | None) -> str | None:
    """Record a race release once; returns a blocker message instead if refused.

    The race row lock serializes concurrent releases so voters are emailed once.
    """
    actor_user_id = _resolve_manager(session_token)
    with DBService.transaction():
        Race.require_by_id(race_id, lock=True)
        blocked = release_blocker(race_id)
        if blocked:
            return blocked
        record_election(
            actor_user_id=actor_user_id,
            action=AuditAction.RACE_RESULTS_RELEASED,
            table_name="race",
            row_id=race_id,
        )
    return None


# deletes one record + audit in a single transaction, gives back its name
# gone is a 404, opened or retained ballot is a 409
def delete_record(kind: str, record_id: int, session_token: str | None) -> str:
    actor_user_id = _resolve_manager(session_token)
    deleters = {
        "elections": _delete_election,
        "races": _delete_race,
        "candidates": _delete_candidate,
    }
    try:
        with DBService.transaction():
            return deleters[kind](record_id, actor_user_id)
    except ValueError as error:
        raise validation_error(error) from None


# takes its races, candidates and precincts with it
def _delete_election(election_id: int, actor_user_id: int) -> str:
    election = _lock_editable_election(election_id, actor_user_id, "deleted")
    precinct_ids = ElectionPrecinct.precinct_ids_for_election(election_id)
    election.remove()
    record_election(
        actor_user_id=actor_user_id,
        action=AuditAction.ELECTION_DELETED,
        table_name="election",
        row_id=election_id,
        summary=(
            f"title={election.name}; "
            f"precincts={','.join(str(number) for number in precinct_ids)}"
        ),
    )
    return election.name


# takes its candidates and precincts with it
def _delete_race(race_id: int, actor_user_id: int) -> str:
    race = Race.get_by_id(race_id)
    if race is None:
        raise _gone("race")
    _lock_editable_election(race.election_id, actor_user_id, "deleted")
    try:
        Race.require_by_id(race_id, lock=True)
    except ValueError:
        raise _gone("race") from None
    name = Race.remove(race_id, actor_user_id=actor_user_id)
    record_election(
        actor_user_id=actor_user_id,
        action=AuditAction.RACE_DELETED,
        table_name="race",
        row_id=race_id,
        summary=f"title={name}; election_id={race.election_id}",
    )
    return name


# the race may go back to unopposed
def _delete_candidate(candidate_id: int, actor_user_id: int) -> str:
    candidate = Candidate.get_by_id(candidate_id)
    race = Race.get_by_id(candidate.race_id) if candidate is not None else None
    if candidate is None or race is None:
        raise _gone("candidate")
    _lock_editable_election(race.election_id, actor_user_id, "deleted")
    if Candidate.get_by_id(candidate_id, lock=True) is None:
        raise _gone("candidate")
    name = Candidate.remove(candidate_id, actor_user_id=actor_user_id)
    Race.update(
        race.race_id,
        actor_user_id=actor_user_id,
        unopposed=len(Candidate.list_for_race_id(race.race_id)) < 2,
    )
    record_election(
        actor_user_id=actor_user_id,
        action=AuditAction.CANDIDATE_DELETED,
        table_name="candidate",
        row_id=candidate_id,
        summary=f"name={name}; race_id={race.race_id}",
    )
    return name
