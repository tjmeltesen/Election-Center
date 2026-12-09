from http import HTTPStatus

from controllers.account_creation_views import message_response
from controllers.base.response import Response
from controllers.election_views import (
    CandidateFormView,
    ElectionFormView,
    ElectionResultView,
    RaceFormView,
)
from models.elections import (
    ELECTION_MANAGE_ROLES,
    CandidateInput,
    ElectionInput,
    ElectionValidationError,
    Race,
    RaceInput,
)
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
RACE_FORM_PATH = "/elections/races/new"
RACE_EDIT_PATH = "/elections/races/edit"
CANDIDATE_FORM_PATH = "/elections/candidates/new"
CANDIDATE_EDIT_PATH = "/elections/candidates/edit"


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
def _precincts_or_empty() -> list[tuple[int, str]]:
    try:
        return electionService.precinct_choices()
    except Exception:
        logger.exception("Election precinct choices lookup failed")
        return []


def _elections_or_empty() -> list[tuple[int, str]]:
    try:
        return electionService.election_choices()
    except Exception:
        logger.exception("Election choices lookup failed")
        return []


def _constituencies_or_empty() -> list[tuple[int, str]]:
    try:
        return electionService.constituency_choices()
    except Exception:
        logger.exception("Election constituency choices lookup failed")
        return []


def _races_or_empty() -> list[tuple[int, str]]:
    try:
        return electionService.race_choices()
    except Exception:
        logger.exception("Election race choices lookup failed")
        return []


# the fixed election and constituency labels an edited race shows;
# a failure here is logged and ignored
def _race_labels(race: Race | None) -> tuple[str, str]:
    if race is None:
        return "", ""
    try:
        election = electionService.get_election(race.election_id)
        election_label = (
            f"{election.name} ({election.start_date:%Y-%m-%d})"
            if election is not None
            else ""
        )
        constituencies = dict(electionService.constituency_choices())
        return election_label, constituencies.get(race.constituency_id or 0, "")
    except Exception:
        logger.exception("Election race label lookup failed")
        return "", ""


# the fixed race label an edited candidate shows;
# a failure here is logged and ignored
def _candidate_race_label(race_id: int) -> str:
    try:
        race = electionService.get_race(race_id)
        if race is None:
            return ""
        election = electionService.get_election(race.election_id)
        election_name = election.name if election is not None else ""
        return f"{race.name} - {election_name}"
    except Exception:
        logger.exception("Election candidate race label lookup failed")
        return ""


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
        choices = electionService.precinct_choices()
    except Exception:
        return _load_failed("election")
    return ElectionFormView(
        role,
        generate_csrf_token(session_token, ELECTION_FORM_PATH),
        precinct_choices=choices,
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
    try:
        saved = electionService.create_election(data, session_token)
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
            precinct_choices=_precincts_or_empty(),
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
            precinct_choices=_precincts_or_empty(),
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
        choices = electionService.precinct_choices()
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
        precinct_choices=choices,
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
    try:
        saved, changed = electionService.update_election(number, data, session_token)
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
        return ElectionFormView(
            role,
            form_token,
            data,
            error.errors,
            number,
            precinct_choices=_precincts_or_empty(),
        ).render(error.status)
    except PermissionError:
        return _not_permitted("edit")
    except Exception:
        logger.exception("Election edit failed")
        errors = {
            "save": "Unable to save this election. Check the list before retrying."
        }
        return ElectionFormView(
            role,
            form_token,
            data,
            errors,
            number,
            precinct_choices=_precincts_or_empty(),
        ).render(HTTPStatus.SERVICE_UNAVAILABLE)
    return ElectionResultView(
        role, "elections", saved.name, "updated" if changed else "unchanged"
    ).render()


# ---------------------------------------------------------------------------
# races
# ---------------------------------------------------------------------------


# the add form, GET /elections/races/new; election_id preselects an election
def race_form(election_id: str = "", session_token: str | None = None) -> Response:
    role = _current_role(session_token)
    denial = check_permission(role, ELECTION_MANAGE_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    try:
        elections = electionService.election_choices()
        constituencies = electionService.constituency_choices()
        precincts = electionService.precinct_choices()
    except Exception:
        return _load_failed("race")
    picked = election_id if valid_record_id(election_id) else ""
    return RaceFormView(
        role,
        generate_csrf_token(session_token, RACE_FORM_PATH),
        RaceInput(election_id=picked),
        election_choices=elections,
        constituency_choices=constituencies,
        precinct_choices=precincts,
    ).render()


# what the race form sent, used by both the add and edit submission
def _race_input(submission: dict[str, object]) -> RaceInput:
    return RaceInput(
        election_id=_text(submission, "election_id"),
        constituency_id=_text(submission, "constituency_id"),
        office_name=_text(submission, "office_name"),
        race_title=_text(submission, "race_title"),
        term_length=_text(submission, "term_length"),
        precinct_ids=_picked_ids(submission),
    )


# saves what the add form sent, POST /elections/races/new
def race_submission(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    role = _current_role(session_token)
    denial = check_permission(role, ELECTION_MANAGE_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    if not validate_csrf_token(session_token, RACE_FORM_PATH, csrf_token):
        return _csrf_failed()
    data = _race_input(submission)
    form_token = generate_csrf_token(session_token, RACE_FORM_PATH)
    try:
        saved = electionService.create_race(data, session_token)
    except ElectionValidationError as error:
        logger.warning(
            "Race save rejected: status=%s field_errors=%s",
            error.status,
            error.errors,
        )
        return RaceFormView(
            role,
            form_token,
            data,
            error.errors,
            election_choices=_elections_or_empty(),
            constituency_choices=_constituencies_or_empty(),
            precinct_choices=_precincts_or_empty(),
        ).render(error.status)
    except PermissionError:
        return _not_permitted("race save")
    except Exception:
        logger.exception("Race save failed")
        errors = {"save": "Unable to save this race. Check the list before retrying."}
        return RaceFormView(
            role,
            form_token,
            data,
            errors,
            election_choices=_elections_or_empty(),
            constituency_choices=_constituencies_or_empty(),
            precinct_choices=_precincts_or_empty(),
        ).render(HTTPStatus.SERVICE_UNAVAILABLE)
    return ElectionResultView(role, "races", saved.name).render()


# what a race looks like back in the form fields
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


# the edit form, GET /elections/races/edit
def race_edit_form(race_id: str = "", session_token: str | None = None) -> Response:
    role = _current_role(session_token)
    denial = check_permission(role, ELECTION_MANAGE_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    try:
        number = _record_id(race_id, "race_id")
    except ValueError:
        return _bad_record_id("race")
    try:
        race = electionService.get_race(number)
        stored = _race_as_input(race) if race is not None else None
        precincts = electionService.precinct_choices()
    except Exception:
        return _load_failed("race")
    if race is None or stored is None:
        logger.warning("Race edit rejected: status=404 reason=race_not_found")
        return message_response("This race no longer exists.", HTTPStatus.NOT_FOUND)
    election_label, constituency_label = _race_labels(race)
    return RaceFormView(
        role,
        generate_csrf_token(session_token, RACE_EDIT_PATH),
        stored,
        race_id=number,
        election_label=election_label,
        constituency_label=constituency_label,
        precinct_choices=precincts,
    ).render()


# saves what the edit form sent, POST /elections/races/edit
def race_edit_submission(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    role = _current_role(session_token)
    denial = check_permission(role, ELECTION_MANAGE_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    if not validate_csrf_token(session_token, RACE_EDIT_PATH, csrf_token):
        return _csrf_failed()
    try:
        number = _record_id(_text(submission, "race_id"), "race_id")
    except ValueError:
        return _bad_record_id("race")
    data = _race_input(submission)
    form_token = generate_csrf_token(session_token, RACE_EDIT_PATH)

    # the labels for a form that's shown again, looked up while things failed
    def _shown_again(errors: dict[str, str], status: HTTPStatus) -> Response:
        try:
            race = electionService.get_race(number)
        except Exception:
            race = None
        election_label, constituency_label = _race_labels(race)
        return RaceFormView(
            role,
            form_token,
            data,
            errors,
            number,
            election_label=election_label,
            constituency_label=constituency_label,
            precinct_choices=_precincts_or_empty(),
        ).render(status)

    try:
        saved, changed = electionService.update_race(number, data, session_token)
    except ElectionValidationError as error:
        logger.warning(
            "Race edit rejected: status=%s field_errors=%s",
            error.status,
            error.errors,
        )
        if error.status == HTTPStatus.NOT_FOUND:
            return message_response(
                error.errors.get("save", "This race no longer exists."),
                HTTPStatus.NOT_FOUND,
            )
        return _shown_again(error.errors, HTTPStatus(error.status))
    except PermissionError:
        return _not_permitted("race edit")
    except Exception:
        logger.exception("Race edit failed")
        errors = {"save": "Unable to save this race. Check the list before retrying."}
        return _shown_again(errors, HTTPStatus.SERVICE_UNAVAILABLE)
    return ElectionResultView(
        role, "races", saved.name, "updated" if changed else "unchanged"
    ).render()


# ---------------------------------------------------------------------------
# candidates
# ---------------------------------------------------------------------------


# the add form, GET /elections/candidates/new; race_id preselects a race
def candidate_form(race_id: str = "", session_token: str | None = None) -> Response:
    role = _current_role(session_token)
    denial = check_permission(role, ELECTION_MANAGE_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    try:
        races = electionService.race_choices()
    except Exception:
        return _load_failed("candidate")
    picked = race_id if valid_record_id(race_id) else ""
    return CandidateFormView(
        role,
        generate_csrf_token(session_token, CANDIDATE_FORM_PATH),
        CandidateInput(race_id=picked),
        race_choices=races,
    ).render()


# what the candidate form sent, used by both the add and edit submission
def _candidate_input(submission: dict[str, object]) -> CandidateInput:
    return CandidateInput(
        race_id=_text(submission, "race_id"),
        full_name=_text(submission, "full_name"),
        party_affiliation=_text(submission, "party_affiliation"),
        biography=_text(submission, "biography"),
        platform_summary=_text(submission, "platform_summary"),
    )


# saves what the add form sent, POST /elections/candidates/new
def candidate_submission(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    role = _current_role(session_token)
    denial = check_permission(role, ELECTION_MANAGE_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    if not validate_csrf_token(session_token, CANDIDATE_FORM_PATH, csrf_token):
        return _csrf_failed()
    data = _candidate_input(submission)
    form_token = generate_csrf_token(session_token, CANDIDATE_FORM_PATH)
    try:
        saved = electionService.create_candidate(data, session_token)
    except ElectionValidationError as error:
        logger.warning(
            "Candidate save rejected: status=%s field_errors=%s",
            error.status,
            error.errors,
        )
        return CandidateFormView(
            role, form_token, data, error.errors, race_choices=_races_or_empty()
        ).render(error.status)
    except PermissionError:
        return _not_permitted("candidate save")
    except Exception:
        logger.exception("Candidate save failed")
        errors = {
            "save": "Unable to save this candidate. Check the list before retrying."
        }
        return CandidateFormView(
            role, form_token, data, errors, race_choices=_races_or_empty()
        ).render(HTTPStatus.SERVICE_UNAVAILABLE)
    return ElectionResultView(role, "candidates", saved.name).render()


# the edit form, GET /elections/candidates/edit
def candidate_edit_form(
    candidate_id: str = "", session_token: str | None = None
) -> Response:
    role = _current_role(session_token)
    denial = check_permission(role, ELECTION_MANAGE_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    try:
        number = _record_id(candidate_id, "candidate_id")
    except ValueError:
        return _bad_record_id("candidate")
    try:
        candidate = electionService.get_candidate(number)
    except Exception:
        return _load_failed("candidate")
    if candidate is None:
        logger.warning("Candidate edit rejected: status=404 reason=candidate_not_found")
        return message_response(
            "This candidate no longer exists.", HTTPStatus.NOT_FOUND
        )
    stored = CandidateInput(
        race_id=str(candidate.race_id),
        full_name=candidate.name,
        party_affiliation=candidate.party_affiliation or "",
        biography=candidate.biography or "",
        platform_summary=candidate.platform_summary or "",
    )
    return CandidateFormView(
        role,
        generate_csrf_token(session_token, CANDIDATE_EDIT_PATH),
        stored,
        candidate_id=number,
        race_label=_candidate_race_label(candidate.race_id),
    ).render()


# saves what the edit form sent, POST /elections/candidates/edit
def candidate_edit_submission(
    session_token: str | None = None, csrf_token: str = "", **submission: object
) -> Response:
    role = _current_role(session_token)
    denial = check_permission(role, ELECTION_MANAGE_ROLES)
    if denial is not None:
        return denial
    assert role is not None
    if not validate_csrf_token(session_token, CANDIDATE_EDIT_PATH, csrf_token):
        return _csrf_failed()
    try:
        number = _record_id(_text(submission, "candidate_id"), "candidate_id")
    except ValueError:
        return _bad_record_id("candidate")
    data = _candidate_input(submission)
    form_token = generate_csrf_token(session_token, CANDIDATE_EDIT_PATH)

    # the race label for a form that's shown again, looked up while things failed
    def _shown_again(errors: dict[str, str], status: HTTPStatus) -> Response:
        try:
            candidate = electionService.get_candidate(number)
            label = (
                _candidate_race_label(candidate.race_id)
                if candidate is not None
                else ""
            )
        except Exception:
            label = ""
        return CandidateFormView(
            role, form_token, data, errors, number, race_label=label
        ).render(status)

    try:
        saved, changed = electionService.update_candidate(number, data, session_token)
    except ElectionValidationError as error:
        logger.warning(
            "Candidate edit rejected: status=%s field_errors=%s",
            error.status,
            error.errors,
        )
        if error.status == HTTPStatus.NOT_FOUND:
            return message_response(
                error.errors.get("save", "This candidate no longer exists."),
                HTTPStatus.NOT_FOUND,
            )
        return _shown_again(error.errors, HTTPStatus(error.status))
    except PermissionError:
        return _not_permitted("candidate edit")
    except Exception:
        logger.exception("Candidate edit failed")
        errors = {
            "save": "Unable to save this candidate. Check the list before retrying."
        }
        return _shown_again(errors, HTTPStatus.SERVICE_UNAVAILABLE)
    return ElectionResultView(
        role, "candidates", saved.name, "updated" if changed else "unchanged"
    ).render()
