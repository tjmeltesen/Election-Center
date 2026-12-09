from http import HTTPStatus

from controllers.base.response import Response
from controllers.election_views import ElectionDashboardView
from models.elections import ELECTION_STATUSES, ELECTION_VIEW_ROLES
from services.internal import electionService
from services.logger import get_logger
from services.security import session
from services.security.rbac import check_permission
from services.security.submissionValidation import parsed_date

# make a logger named after this file
logger = get_logger(__name__)


def election_dashboard(
    *,
    tab: str = "",
    status: str = "",
    date: str = "",
    q: str = "",
    notice: str = "",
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

    view = ElectionDashboardView(role=role, statuses=ELECTION_STATUSES)
    view.message = {"deleted": "Election record deleted."}.get(notice, "")
    if tab not in ("", "elections"):
        view.message = "Select a supported election section."
        return view.render(HTTPStatus.BAD_REQUEST)
    if status and status not in ELECTION_STATUSES:
        view.message = "Select a valid filter option."
        return view.render(HTTPStatus.BAD_REQUEST)
    day = parsed_date(date) if date else None
    if date and day is None:
        view.message = "Select a valid filter option."
        return view.render(HTTPStatus.BAD_REQUEST)

    view.status = status
    view.polling_date = date
    view.title_filter = q.strip()
    try:
        view.elections = electionService.list_elections(
            status or None, day, view.title_filter or None, central_date=True
        )
        view.election_precincts = {
            election.election_id: len(
                electionService.election_precinct_ids(election.election_id)
            )
            for election in view.elections
        }
    except Exception:
        logger.exception("Election lookup failed")
        view.message = "Unable to load election records."
        return view.render(HTTPStatus.SERVICE_UNAVAILABLE)
    return view.render()
