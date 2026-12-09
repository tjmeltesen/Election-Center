from http import HTTPStatus

from pydantic import TypeAdapter, ValidationError

from controllers.account_creation_views import message_response
from controllers.base.response import Response
from controllers.election_views import (
    ElectionFormView,
    ElectionResultView,
)
from models.elections import (
    ELECTION_MANAGE_ROLES,
    ElectionInput,
    ElectionValidationError,
    Race,
    RaceInput,
)
from models.elections.errors import CandidateSetupInput, RaceSetupInput
from services.internal import electionService
from services.logger import get_logger
from services.security import session
from services.security.electionValidation import valid_record_id
from services.security.hashing import generate_csrf_token, validate_csrf_token
from services.security.rbac import check_permission
from services.timezones import CENTRAL_TIME_ZONE, utc_to_central

# make a logger named after this file
logger = get_logger(__name__)

# the urls the forms post to, each csrf token is tied to its own url
ELECTION_FORM_PATH = "/elections/new"
ELECTION_EDIT_PATH = "/elections/edit"
_RACE_SETUP = TypeAdapter(list[RaceSetupInput])


def _setup_races(submission: dict[str, object]) -> list[RaceSetupInput]:
    try:
        return _RACE_SETUP.validate_json(_text(submission, "races") or "[]")
    except ValidationError:
        raise ElectionValidationError(
            {"save": "Invalid race or candidate data."}
        ) from None


# looks up the logged in role; a failed lookup is logged and means logged out
def _current_role(session_token: str | None) -> str | None:
    try:
        account = session.get_session(session_token)
    except Exception:
        logger.exception("Election session lookup failed")
        return None
    return str(account["role_name"]) if account else None


# one text field from the form; anything that isn't text counts as blank
def _text(submission: dict[str, object], name: str) -> str:
    value = submission.get(name, "")
    return value if isinstance(value, str) else ""


# the picked precincts; the picker posts a tuple, a single pick can be text
def _picked_ids(submission: dict[str, object]) -> tuple[str, ...]:
    value = submission.get("precinct_ids", ())
    if isinstance(value, str):
        return (value,) if value else ()
    if isinstance(value, (list, tuple)):
        return tuple(item for item in value if isinstance(item, str))
    return ()


# turns a record id into a number; a bad one logs the field name only
def _record_id(value: str, field: str) -> int:
    if valid_record_id(value):
        return int(value)
    logger.warning(
        "Election form rejected: status=400 field=%s reason=expected_positive_integer",
        field,
    )
    raise ValueError("Invalid record id")


# the 400 page for a record id that isn't a real number
def _bad_record_id(noun: str) -> Response:
    return message_response(
        f"Select an existing {noun} to edit.", HTTPStatus.BAD_REQUEST
    )


# the 403 page for a form token that doesn't match
def _csrf_failed() -> Response:
    return message_response(
        "Invalid or expired form. Reload and try again.", HTTPStatus.FORBIDDEN
    )


# the 403 page when the service says they aren't allowed
def _not_permitted(what: str) -> Response:
    logger.warning("Election %s rejected: status=403 reason=role_not_permitted", what)
    return message_response("Administrator access is required.", HTTPStatus.FORBIDDEN)


# the 503 page for a form that couldn't be loaded
def _load_failed(noun: str) -> Response:
    logger.exception("Election form lookup failed: noun=%s", noun)
    return message_response(
        f"Unable to load this {noun} form. Please try again.",
        HTTPStatus.SERVICE_UNAVAILABLE,
    )


# choices for a form that's shown again while handling another problem,
# so a failure here is logged and ignored
def _precinct_groups_or_empty() -> dict[str, list[tuple[int, str]]]:
    try:
        return electionService.precinct_groups()
    except Exception:
        logger.exception("Election precinct groups lookup failed")
        return {}


def _constituencies_or_empty() -> list[tuple[int, str]]:
    try:
        return electionService.constituency_choices()
    except Exception:
        logger.exception("Election constituency choices lookup failed")
        return []


# ---------------------------------------------------------------------------
# elections
# ---------------------------------------------------------------------------


# the add form, GET /elections/new
def election_form(session_token: str | None = None) -> Response:
    role = _current_role(session_token)
    denial = check_permission(role, ELECTION_MANAGE_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    try:
        groups = electionService.precinct_groups()
        constituencies = electionService.constituency_choices()
    except Exception:
        return _load_failed("election")
    return ElectionFormView(
        role,
        generate_csrf_token(session_token, ELECTION_FORM_PATH),
        precinct_groups=groups,
        constituency_choices=constituencies,
    ).render()


# saves what the add form sent, POST /elections/new
def election_submission(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    role = _current_role(session_token)
    denial = check_permission(role, ELECTION_MANAGE_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    if not validate_csrf_token(session_token, ELECTION_FORM_PATH, csrf_token):
        return _csrf_failed()
    data = ElectionInput(
        title=_text(submission, "title"),
        polling_date=_text(submission, "polling_date"),
        start_time=_text(submission, "start_time"),
        end_time=_text(submission, "end_time"),
        precinct_ids=_picked_ids(submission),
        end_date=_text(submission, "end_date"),
        time_zone=(
            _text(submission, "time_zone") if "time_zone" in submission else "UTC"
        ),
    )
    form_token = generate_csrf_token(session_token, ELECTION_FORM_PATH)
    races: list[RaceSetupInput] = []
    try:
        races = _setup_races(submission)
        saved = electionService.create_election_setup(data, races, session_token)
    # bad or duplicate input, show the form again with the messages
    # the log has the field names and messages, never what they typed
    except ElectionValidationError as error:
        logger.warning(
            "Election save rejected: status=%s field_errors=%s",
            error.status,
            error.errors,
        )
        return ElectionFormView(
            role,
            form_token,
            data,
            error.errors,
            precinct_groups=_precinct_groups_or_empty(),
            constituency_choices=_constituencies_or_empty(),
            races=races,
        ).render(error.status)
    except PermissionError:
        return _not_permitted("save")
    # anything else is our problem, log it and show the form again with a 503
    except Exception:
        logger.exception("Election save failed")
        errors = {
            "save": "Unable to save this election. Check the list before retrying."
        }
        return ElectionFormView(
            role,
            form_token,
            data,
            errors,
            precinct_groups=_precinct_groups_or_empty(),
            constituency_choices=_constituencies_or_empty(),
            races=races,
        ).render(HTTPStatus.SERVICE_UNAVAILABLE)
    return ElectionResultView(role, "elections", saved.name).render()


# what an election looks like back in the form fields
def _election_as_input(election_id: int) -> ElectionInput | None:
    election = electionService.get_election(election_id)
    if election is None:
        return None
    precincts = electionService.election_precinct_ids(election_id)
    starts = utc_to_central(election.start_date)
    ends = utc_to_central(election.end_date)
    return ElectionInput(
        title=election.name,
        polling_date=f"{starts:%Y-%m-%d}",
        start_time=f"{starts:%H:%M}",
        end_time=f"{ends:%H:%M}",
        precinct_ids=tuple(str(number) for number in precincts),
        end_date=f"{ends:%Y-%m-%d}",
        time_zone=CENTRAL_TIME_ZONE,
    )


# the edit form, GET /elections/edit
def election_edit_form(
    election_id: str = "", session_token: str | None = None
) -> Response:
    role = _current_role(session_token)
    denial = check_permission(role, ELECTION_MANAGE_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    try:
        number = _record_id(election_id, "election_id")
    except ValueError:
        return _bad_record_id("election")
    try:
        stored = _election_as_input(number)
        groups = electionService.precinct_groups()
        constituencies = electionService.constituency_choices()
        saved_races = _saved_races(number)
    except Exception:
        return _load_failed("election")
    if stored is None:
        logger.warning("Election edit rejected: status=404 reason=election_not_found")
        return message_response("This election no longer exists.", HTTPStatus.NOT_FOUND)
    return ElectionFormView(
        role,
        generate_csrf_token(session_token, ELECTION_EDIT_PATH),
        stored,
        election_id=number,
        precinct_groups=groups,
        constituency_choices=constituencies,
        saved_races=saved_races,
    ).render()


# saves what the edit form sent, POST /elections/edit
def election_edit_submission(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    role = _current_role(session_token)
    denial = check_permission(role, ELECTION_MANAGE_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    if not validate_csrf_token(session_token, ELECTION_EDIT_PATH, csrf_token):
        return _csrf_failed()
    try:
        number = _record_id(_text(submission, "election_id"), "election_id")
    except ValueError:
        return _bad_record_id("election")
    data = ElectionInput(
        title=_text(submission, "title"),
        polling_date=_text(submission, "polling_date"),
        start_time=_text(submission, "start_time"),
        end_time=_text(submission, "end_time"),
        precinct_ids=_picked_ids(submission),
        end_date=_text(submission, "end_date"),
        time_zone=(
            _text(submission, "time_zone") if "time_zone" in submission else "UTC"
        ),
    )
    form_token = generate_csrf_token(session_token, ELECTION_EDIT_PATH)
    races: list[RaceSetupInput] = []
    try:
        races = _setup_races(submission)
        saved, changed = electionService.update_election_setup(
            number, data, races, session_token
        )
    # bad or duplicate input, show the form again; a gone election is a 404
    except ElectionValidationError as error:
        logger.warning(
            "Election edit rejected: status=%s field_errors=%s",
            error.status,
            error.errors,
        )
        if error.status == HTTPStatus.NOT_FOUND:
            return message_response(
                error.errors.get("save", "This election no longer exists."),
                HTTPStatus.NOT_FOUND,
            )
        errors, status = error.errors, error.status
    except PermissionError:
        return _not_permitted("edit")
    except Exception:
        logger.exception("Election edit failed")
        errors = {
            "save": "Unable to save this election. Check the list before retrying."
        }
        status = HTTPStatus.SERVICE_UNAVAILABLE
    else:
        return ElectionResultView(
            role, "elections", saved.name, "updated" if changed else "unchanged"
        ).render()
    return ElectionFormView(
        role,
        form_token,
        data,
        errors,
        number,
        precinct_groups=_precinct_groups_or_empty(),
        constituency_choices=_constituencies_or_empty(),
        saved_races=_saved_races_or_empty(number),
        races=races,
    ).render(status)


def _saved_races(election_id: int) -> list[RaceSetupInput]:
    return [
        RaceSetupInput(
            race=_race_as_input(race),
            existing_race_id=str(race.race_id),
            candidates=[
                CandidateSetupInput(
                    race_id=str(candidate.race_id),
                    full_name=candidate.name,
                    party_affiliation=candidate.party_affiliation or "",
                    biography=candidate.biography or "",
                    platform_summary=candidate.platform_summary or "",
                    existing_candidate_id=str(candidate.candidate_id),
                )
                for candidate in electionService.list_candidates(race.race_id)
            ],
        )
        for race in electionService.list_races(election_id)
    ]


def _saved_races_or_empty(election_id: int) -> list[RaceSetupInput]:
    try:
        return _saved_races(election_id)
    except Exception:
        logger.exception("Saved election races lookup failed")
        return []


def _race_as_input(race: Race) -> RaceInput:
    precincts = electionService.race_precinct_ids(race)
    return RaceInput(
        election_id=str(race.election_id),
        constituency_id=str(race.constituency_id or ""),
        office_name=race.office_name or "",
        race_title=race.name,
        term_length=str(race.term_length_years or ""),
        precinct_ids=tuple(str(number) for number in precincts),
    )
