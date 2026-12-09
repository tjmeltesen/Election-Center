"""Aggregate results for elections that have ended and been declared."""

from http import HTTPStatus

from sqlalchemy import func
from sqlmodel import and_, col, select

from controllers.base.presentation import public_data
from controllers.base.rendering import page_response
from controllers.base.response import Response
from models.dbservice import DBService
from models.elections import Candidate, Election, Race
from models.elections.election import ELECTION_STATUS_DECLARED
from services.security.electionValidation import valid_record_id
from services.security.rbac import check_permission
from services.security.session import get_session
from services.security.submissionValidation import ALLOWED_ROLES


def election_results(
    election_id: str = "", session_token: str | None = None
) -> Response:
    account = get_session(session_token)
    role = str(account["role_name"]) if account else None
    denial = check_permission(role, ALLOWED_ROLES)
    if denial is not None:
        return denial

    released = and_(
        col(Election.end_date) <= func.utc_timestamp(6),
        col(Election.election_status) == ELECTION_STATUS_DECLARED,
    )

    def results_list(status: HTTPStatus = HTTPStatus.OK, error: str = "") -> Response:
        elections = DBService.execute(
            select(Election.election_id, Election.name, Election.end_date)
            .where(released)
            .order_by(col(Election.end_date).desc(), col(Election.election_id))
        ).all()
        return page_response(
            "election-results",
            {
                "role": role,
                "errors": {"election": error} if error else {},
                "elections": public_data(
                    [
                        {"election_id": identifier, "name": name, "end_date": ends}
                        for identifier, name, ends in elections
                    ]
                ),
            },
            status=status,
        )

    if not election_id:
        return results_list()
    if not valid_record_id(election_id):
        return results_list(
            HTTPStatus.BAD_REQUEST, "Select an election from the results list."
        )
    rows = DBService.execute(
        select(Election, Race, Candidate)
        .select_from(Election)
        .outerjoin(Race, col(Race.election_id) == col(Election.election_id))
        .outerjoin(Candidate, col(Candidate.race_id) == col(Race.race_id))
        .where(col(Election.election_id) == int(election_id), released)
        .order_by(
            col(Race.display_order),
            col(Race.race_id),
            col(Candidate.vote_count).desc(),
            col(Candidate.candidate_id),
        )
    ).all()
    if not rows:
        return results_list(
            HTTPStatus.NOT_FOUND, "Results are unavailable for this election."
        )

    races: dict[int, tuple[str, list[dict[str, str | int]]]] = {}
    election = rows[0][0]
    for _, race, candidate in rows:
        if race is None:
            continue
        _, candidates = races.setdefault(race.race_id, (race.name, []))
        if candidate is not None:
            candidates.append({"name": candidate.name, "votes": candidate.vote_count})
    return page_response(
        "election-results",
        {
            "role": role,
            "election": public_data(
                {"name": election.name, "end_date": election.end_date}
            ),
            "races": [
                {"name": race, "candidates": candidates}
                for race, candidates in races.values()
            ],
        },
    )
