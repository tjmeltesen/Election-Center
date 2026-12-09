from http import HTTPStatus

from controllers.base.response import Response
from controllers.geography_views import GeographyView
from controllers.geography_edit import EDIT_PATH
from controllers.precinct_views import NOTICES
from models.geographic import GEOGRAPHY_LEVELS, GEOGRAPHY_ROLES
from models.geographic.dependencies import count_assignments
from services.internal import geographyService, precinctService
from services.logger import get_logger
from services.security import session
from services.security.hashing import generate_csrf_token
from services.security.rbac import check_permission

# make a logger named after this file
logger = get_logger(__name__)


# turns a picked id from the url into a number
# blank means no filter, anything that isn't a positive whole number is an error
# a bad one gets a warning with the field name only, never the value they sent
def _picked_id(value: str, field: str) -> int | None:
    if not value:
        return None
    if not (value.isascii() and value.isdecimal()) or int(value) <= 0:
        logger.warning(
            "Geography filter rejected: status=400 field=%s reason=expected_positive_integer",
            field,
        )
        raise ValueError("Pick a parent from the list.")
    return int(value)


# the /geography page
# level = the tab they picked, with States as the default
# state_id, county_id, city_id = the parent picked in the filter, can be blank
# session_token = their login cookie, the server adds it
def geography_dashboard(
    *,
    level: str = "",
    state_id: str = "",
    county_id: str = "",
    city_id: str = "",
    notice: str = "",
    session_token: str | None = None,
) -> Response:
    # look up who's logged in from their cookie
    # if the lookup fails, log it with its traceback
    # then treat them as logged out
    try:
        account = session.get_session(session_token)
    except Exception:
        logger.exception("Geography session lookup failed")
        account = None
    # get their role
    # ask the checker if that role is allowed
    # if not, send its 401/403 page
    role = str(account["role_name"]) if account else None
    denial = check_permission(role, GEOGRAPHY_ROLES)
    if denial is not None:
        return denial
    assert role is not None

    # build the page
    # if the picked level is unknown, show a 400 without listing records
    # log a warning without the value they sent, then show a 400 with an error message
    level = level or "state"
    view = GeographyView(role=role, level=level)
    if notice == "record-deleted":
        view.message = "Geography record deleted."
    elif level == "precinct":
        view.message = NOTICES.get(notice, "")
    if level not in GEOGRAPHY_LEVELS:
        logger.warning(
            "Geography rejected: status=400 field=level reason=unsupported_level"
        )
        view.level = "state"
        view.message = "Select a supported geographic level."
        return view.render(HTTPStatus.BAD_REQUEST)
    # each tab only reads its own parent id
    # County reads state_id, City reads county_id
    # Precinct and Constituency read city_id
    # a bad one gets a 400 with an error message
    try:
        state_filter = _picked_id(state_id, "state_id") if level == "county" else None
        county_filter = _picked_id(county_id, "county_id") if level == "city" else None
        city_filter = (
            _picked_id(city_id, "city_id")
            if level in ("precinct", "constituency")
            else None
        )
    except ValueError:
        view.message = "Select a valid option from the list."
        return view.render(HTTPStatus.BAD_REQUEST)
    # remember the picked parents so the dropdowns stay on them
    view.state_id = str(state_filter) if state_filter is not None else ""
    view.county_id = str(county_filter) if county_filter is not None else ""
    view.city_id = str(city_filter) if city_filter is not None else ""
    # load what the picked tab needs
    # each tab below State also loads its dropdown choices and parent names
    # if any of it fails, log it with its traceback and show a 503 with a message
    try:
        precinct_rows = precinctService.list_precincts() if level == "precinct" else []
        view.assignment_counts = count_assignments(level)
        if level == "state":
            view.states = geographyService.list_states()
        elif level == "county":
            view.state_choices = geographyService.list_states()
            view.counties = geographyService.list_counties(state_filter)
        elif level == "city":
            view.state_choices = geographyService.list_states()
            view.county_choices = geographyService.list_counties()
            view.cities = geographyService.list_cities(county_filter)
        elif level == "precinct":
            view.state_choices = geographyService.list_states()
            view.county_choices = geographyService.list_counties()
            view.city_choices = geographyService.list_cities()
            view.constituency_choices = geographyService.list_constituencies()
            view.unassigned = precinctService.unassigned_voters()
            view.precinct_rows = [
                row
                for row in precinct_rows
                if city_filter is None or row.precinct.city_id == city_filter
            ]
            view.precincts = [row.precinct for row in view.precinct_rows]
        elif level == "constituency":
            view.state_choices = geographyService.list_states()
            view.county_choices = geographyService.list_counties()
            view.city_choices = geographyService.list_cities()
            view.constituencies = geographyService.list_constituencies(city_filter)
        view.edit_csrf_token = generate_csrf_token(session_token, EDIT_PATH)
    except Exception:
        logger.exception("Geography lookup failed: level=%s", level)
        view.message = f"Unable to load {level} records."
        return view.render(HTTPStatus.SERVICE_UNAVAILABLE)
    # everything looks good, show the normal page
    return view.render()
