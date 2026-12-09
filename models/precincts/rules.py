"""Shared authorization, time and election-freeze checks for UC01 writes."""

from datetime import datetime
from http import HTTPStatus
from typing import cast

from sqlmodel import col, func, select

from models.dbservice import DBService
from models.elections.election import Election
from models.elections.election_precinct import ElectionPrecinct
from models.geographic.precinct import Precinct
from models.precincts.errors import PrecinctError
from models.users.account import Account
from models.users.role import Role

MAX_ID = 2_147_483_647


def database_now() -> datetime:
    """UTC time from the database so every check uses synchronized server time."""
    return cast(datetime, DBService.execute(select(func.utc_timestamp(6))).one())


def require_administrator(actor_user_id: int) -> None:
    """Recheck an Approved Administrator with completed setup (UC01-FR01).

    The account row is locked so a concurrent role change cannot interleave.
    """
    if type(actor_user_id) is not int or not 0 < actor_user_id <= MAX_ID:
        raise PermissionError("An approved Administrator session is required")
    role = DBService.execute(
        select(Role.role_name)
        .select_from(Account)
        .join(Account.role)  # type: ignore[arg-type]
        .where(
            col(Account.user_id) == actor_user_id,
            col(Account.account_status) == "Approved",
            col(Account.must_change_password).is_(False),
        )
        .with_for_update()
    ).first()
    if role != "Administrator":
        raise PermissionError("An approved Administrator session is required")


def lock_precinct(precinct_id: int) -> Precinct:
    """Lock and return a precinct, or raise a not-found error."""
    if type(precinct_id) is not int or not 0 < precinct_id <= MAX_ID:
        raise PrecinctError({"precinct_id": "Select an existing precinct"})
    precinct = DBService.execute(
        select(Precinct)
        .where(col(Precinct.precinct_id) == precinct_id)
        .with_for_update()
    ).first()
    if precinct is None:
        raise PrecinctError(
            {"precinct_id": "This precinct no longer exists"}, HTTPStatus.NOT_FOUND
        )
    return cast(Precinct, precinct)


def elections_underway(precinct_id: int) -> list[Election]:
    """Participating elections that have started and not yet ended."""
    now = database_now()
    return list(
        DBService.execute(
            select(Election)
            .join(
                ElectionPrecinct,
                col(ElectionPrecinct.election_id) == col(Election.election_id),
            )
            .where(
                col(ElectionPrecinct.precinct_id) == precinct_id,
                col(Election.start_date) <= now,
                col(Election.end_date) > now,
            )
            .order_by(col(Election.election_id))
        ).all()
    )


def require_unfrozen(precinct_id: int) -> None:
    """Reject coverage/constituency changes during a started election (UC01-A5)."""
    underway = elections_underway(precinct_id)
    if underway:
        names = ", ".join(election.name for election in underway)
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
