"""Voter search and profile requests (UC04). GET only: nothing changes data (FR11).

Access is restricted to Administrators and Poll Managers by the handler's
ROUTE_PERMISSIONS before these controllers run (FR01, NFR02).
"""

from http import HTTPStatus
from urllib.parse import urlencode

from controllers.base.response import Response
from controllers.voter_search_views import (
    PROFILE_PATH,
    SEARCH_QUERY,
    VoterProfileView,
    VoterSearchView,
    back_to_search_url,
    search_params,
    search_url,
)
from services.internal import voterSearchService
from services.logger import get_logger
from services.security import session as session_service
from services.security.rbac import check_permission
from services.security.searchValidation import (
    SearchRequest,
    parse_search,
    parse_voter_id,
)

logger = get_logger(__name__)


def resolve_search_actor(session_token: str | None) -> tuple[int, str]:
    """Resolve the current actor and authorize voter search."""
    """The signed-in user's id and role, or (0, "") without a session."""
    account = session_service.get_session(session_token)
    if account is None:
        return 0, ""
    return int(account["user_id"]), str(account["role_name"])


def voter_search(*, session_token: str | None = None, **query: str | None) -> Response:
    """Show the search form, and the matching voters when the criteria are valid."""
    raw = {name: query.get(name) for name in SEARCH_QUERY}
    view = VoterSearchView(request=SearchRequest(), role="")
    try:
        actor_user_id, view.role = resolve_search_actor(session_token)
        view.options = voterSearchService.options()
        view.request = parse_search(raw)
    except Exception:
        logger.exception("Voter search page could not load")
        view.request.values = {
            k: v.strip()
            for k, v in raw.items()
            if v and k not in {"sort", "dir", "page"}
        }
        view.message = "Voter search is temporarily unavailable."
        view.retry_url = search_url(view.request.values)
        return view.render(HTTPStatus.SERVICE_UNAVAILABLE)

    request = view.request
    if not request.is_valid:
        logger.warning(
            "Voter search rejected: status=400 fields=%s",
            ",".join(sorted(request.errors)),
        )
        return view.render(HTTPStatus.BAD_REQUEST)

    try:
        view.result = voterSearchService.search(
            request.criteria,
            actor_user_id=actor_user_id,
            page=request.page,
            sort=request.sort,
            direction=request.direction,
        )
    except Exception:
        logger.exception("Voter search query failed")
        view.message = "Unable to search voters right now."
        view.retry_url = search_url(
            search_params(request),
            sort=request.sort,
            direction=request.direction,
            page=request.page,
        )
        return view.render(HTTPStatus.SERVICE_UNAVAILABLE)
    return view.render()


def voter_profile(
    *,
    user_id: str | None = None,
    session_token: str | None = None,
    **query: str | None,
) -> Response:
    """One voter's profile, limited to the fields the viewer's role may see."""
    view = VoterProfileView(back_url=back_to_search_url(query))
    voter_id = parse_voter_id((user_id or "").strip())
    try:
        _, view.role = resolve_search_actor(session_token)
    except Exception:
        logger.exception("Voter profile session lookup failed")
        view.message = "Voter profiles are temporarily unavailable."
        return view.render(HTTPStatus.SERVICE_UNAVAILABLE)

    if voter_id is None:
        logger.warning("Voter profile rejected: status=400 field=user_id")
        view.message = (
            "Invalid voter ID. Return to the search results and select a voter."
        )
        return view.render(HTTPStatus.BAD_REQUEST)

    try:
        view.fields = voterSearchService.profile_for_role(voter_id, view.role)
    except PermissionError:
        # The route already allows only Administrators and Poll Managers;
        # this guards against a role being added to one list but not the other.
        denial = check_permission(view.role, set())
        assert denial is not None
        return denial
    except Exception:
        logger.exception("Voter profile lookup failed")
        view.message = "Unable to load this voter right now."
        view.retry_url = f"{PROFILE_PATH}?{urlencode({'user_id': voter_id, **carried_search_params(query)})}"
        return view.render(HTTPStatus.SERVICE_UNAVAILABLE)

    if view.fields is None:
        logger.warning("Voter profile rejected: status=404 reason=voter_not_found")
        view.message = "Voter not found. They may have been removed."
        return view.render(HTTPStatus.NOT_FOUND)
    return view.render()


def carried_search_params(query: dict[str, str | None]) -> dict[str, str]:
    """Keep supported search parameters for profile navigation."""
    return {
        name: value.strip()
        for name in SEARCH_QUERY
        if (value := query.get(name)) and value.strip()
    }
