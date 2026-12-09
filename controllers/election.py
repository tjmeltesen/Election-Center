from http import HTTPStatus

from controllers.base.response import Response
from controllers.election_views import ELECTION_TABS, ElectionDashboardView
from models.elections import ELECTION_STATUSES, ELECTION_VIEW_ROLES
from services.internal import electionService
from services.logger import get_logger
from services.security import session
from services.security.electionValidation import valid_record_id
from services.security.rbac import check_permission
from services.security.submissionValidation import parsed_date

# make a logger named after this file
logger = get_logger(__name__)


# turns a picked filter id into a number; blank means no filter and a bad one
# logs the field name only, never the value they sent
def _picked_id(value: str, field: str) -> int | None:
    if not value:
        return None
    if not valid_record_id(value):
        logger.warning(
            "Election filter rejected: status=400 field=%s "
            "reason=expected_positive_integer",
            field,
        )
        raise ValueError("Pick an option from the list.")
    return int(value)


# the /elections page; tab picks the section and each tab has its own filters
def election_dashboard(
    *,
    tab: str = "",
    status: str = "",
    date: str = "",
    q: str = "",
    election_id: str = "",
    office: str = "",
    race_id: str = "",
    session_token: str | None = None,
) -> Response:
    # look up who's logged in; a failed lookup is logged and means logged out
    try:
        account = session.get_session(session_token)
    except Exception:
        logger.exception("Election session lookup failed")
        account = None
    # get their role and ask the checker if that role is allowed
    role = str(account["role_name"]) if account else None
    denial = check_permission(role, ELECTION_VIEW_ROLES)
    if denial is not None:
        return denial
    assert role is not None

    # build the page; a blank tab means Elections, an unknown tab is a 400
    picked_tab = tab or "elections"
    view = ElectionDashboardView(role=role, tab="elections")
    if picked_tab not in ELECTION_TABS:
        logger.warning("Election rejected: status=400 field=tab reason=unsupported_tab")
        view.message = "Select a supported election section."
        return view.render(HTTPStatus.BAD_REQUEST)
    view.tab = picked_tab

    # each tab only reads its own filters, a bad one is a 400
    view.statuses = ELECTION_STATUSES
    try:
        status_filter = None
        date_filter = None
        title_filter = None
        election_filter = None
        office_filter = None
        race_filter = None
        if picked_tab == "elections":
            if status:
                if status not in ELECTION_STATUSES:
                    logger.warning(
                        "Election filter rejected: status=400 field=status "
                        "reason=unsupported_status"
                    )
                    raise ValueError("Pick a supported status.")
                status_filter = status
                view.status = status
            if date:
                date_filter = parsed_date(date)
                if date_filter is None:
                    logger.warning(
                        "Election filter rejected: status=400 field=date "
                        "reason=expected_iso_date"
                    )
                    raise ValueError("Enter the polling date as YYYY-MM-DD.")
                view.polling_date = date
            if q.strip():
                title_filter = q.strip()
                view.title_filter = title_filter
        elif picked_tab == "races":
            election_filter = _picked_id(election_id, "election_id")
            view.election_id = str(election_filter) if election_filter else ""
            if office.strip():
                office_filter = office.strip()
                view.office = office_filter
        elif picked_tab == "candidates":
            race_filter = _picked_id(race_id, "race_id")
            view.race_id = str(race_filter) if race_filter else ""
    except ValueError:
        view.message = "Select a valid filter option."
        return view.render(HTTPStatus.BAD_REQUEST)

    # load what the picked tab needs; a failure is logged and shown as a 503
    try:
        if picked_tab == "elections":
            view.elections = electionService.list_elections(
                status_filter, date_filter, title_filter, central_date=True
            )
            view.election_precincts = {
                election.election_id: len(
                    electionService.election_precinct_ids(election.election_id)
                )
                for election in view.elections
            }
        elif picked_tab == "races":
            all_elections = electionService.list_elections()
            view.election_names = {
                election.election_id: election.name for election in all_elections
            }
            view.election_choices = [
                (election.election_id, election.name) for election in all_elections
            ]
            view.constituency_names = dict(electionService.constituency_choices())
            view.races = electionService.list_races(election_filter, office_filter)
            view.race_precincts = {
                race.race_id: len(electionService.race_precinct_ids(race))
                for race in view.races
            }
        elif picked_tab == "candidates":
            election_names = {
                election.election_id: election.name
                for election in electionService.list_elections()
            }
            # the filter offers every race, not just the ones still editable
            view.race_choices = [
                (
                    race.race_id,
                    f"{race.name} - " f"{election_names.get(race.election_id, '')}",
                )
                for race in electionService.list_races()
            ]
            if race_filter is not None:
                view.candidates = electionService.list_candidates(race_filter)
    except Exception:
        logger.exception("Election lookup failed: tab=%s", picked_tab)
        view.message = f"Unable to load {ELECTION_TABS[picked_tab].lower()} records."
        return view.render(HTTPStatus.SERVICE_UNAVAILABLE)
    # everything looks good, show the normal page
    return view.render()
