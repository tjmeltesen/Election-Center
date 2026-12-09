"""Election locks, source freeze, and ballot pair authorization."""

from datetime import datetime
from typing import cast

from sqlalchemy.orm import contains_eager
from sqlmodel import col, func, select

from models.dbservice import DBService
from models.elections.election import Election
from models.elections.election_precinct import ElectionPrecinct
from models.elections.manager_assignment import ManagerAssignment
from models.geographic.city import City
from models.geographic.county import County
from models.geographic.precinct import Precinct
from models.geographic.state import State
from models.users.account import Account
from models.users.role import Role


class BallotError(ValueError):
    """A safe message about ballot data or an unavailable operation."""


class BallotAccessError(BallotError):
    """The current account cannot perform the requested ballot operation."""


class BallotConflictError(BallotError):
    """The ballot changed or its current lifecycle prevents this operation."""


def role_for(actor_user_id: int, *, lock: bool) -> str:
    query = (
        select(col(Role.role_name))
        .select_from(Account)
        .join(Account.role)  # type: ignore[arg-type]
        .where(
            col(Account.user_id) == actor_user_id,
            col(Account.account_status) == "Approved",
            col(Account.must_change_password).is_(False),
        )
    )
    role = DBService.execute(query.with_for_update() if lock else query).first()
    if role not in {"Administrator", "Poll Manager"}:
        raise BallotAccessError("Access denied for this account")
    return cast(str, role)


def check_assignment(
    actor_user_id: int,
    election_id: int,
    precinct_id: int,
    *,
    lock: bool,
) -> None:
    query = (
        select(func.coalesce(ManagerAssignment.precinct_id, Account.precinct_id))
        .select_from(Account)
        .outerjoin(
            ManagerAssignment,
            (col(ManagerAssignment.election_id) == election_id)
            & (col(ManagerAssignment.manager_account_id) == col(Account.user_id)),
        )
        .where(col(Account.user_id) == actor_user_id)
    )
    assignment = DBService.execute(query.with_for_update() if lock else query).first()
    if assignment != precinct_id:
        raise BallotAccessError("Access denied for this precinct")


def lock_pair(election_id: int, precinct_id: int) -> tuple[Election, Precinct]:
    if any(
        type(identifier) is not int or identifier <= 0
        for identifier in (election_id, precinct_id)
    ):
        raise BallotError("Enter a valid election and precinct identifier")
    try:
        election = lock_election(election_id)
        require_participation(election_id, precinct_id)
    except ValueError as error:
        raise BallotError(str(error)) from None
    precinct = DBService.execute(
        select(Precinct)
        .where(col(Precinct.precinct_id) == precinct_id)
        .with_for_update()
    ).one()
    return election, precinct


def read_pair(election_id: int, precinct_id: int) -> tuple[Election, Precinct]:
    """Read a participating pair for a display request."""
    if any(
        type(identifier) is not int or identifier <= 0
        for identifier in (election_id, precinct_id)
    ):
        raise BallotError("Enter a valid election and precinct identifier")
    try:
        positive_id(election_id)
    except ValueError as error:
        raise BallotError(str(error)) from None
    pair = DBService.execute(
        select(Election, Precinct)
        .select_from(Election)
        .outerjoin(
            ElectionPrecinct,
            (col(ElectionPrecinct.election_id) == col(Election.election_id))
            & (col(ElectionPrecinct.precinct_id) == precinct_id),
        )
        .outerjoin(ElectionPrecinct.precinct)  # type: ignore[arg-type]
        .where(col(Election.election_id) == election_id)
    ).first()
    if pair is None:
        raise BallotError("Election does not exist")
    election, precinct = pair
    if precinct is None:
        raise BallotError("Precinct does not participate in this election")
    return election, precinct


def participating_pairs(
    *,
    manager_id: int | None,
    election_name: str = "",
    precinct_search: str = "",
    ungenerated_only: bool = False,
) -> list[tuple[Election, Precinct]]:
    """Read participation, optionally scoped to an assigned manager."""
    from models.elections.ballot import Ballot

    city = Precinct.city
    county = City.county
    state = County.state
    query = (
        select(Election, Precinct)
        .select_from(ElectionPrecinct)
        .join(ElectionPrecinct.election)  # type: ignore[arg-type]
        .join(ElectionPrecinct.precinct)  # type: ignore[arg-type]
        .join(city)  # type: ignore[arg-type]
        .join(county)  # type: ignore[arg-type]
        .join(state)  # type: ignore[arg-type]
        .options(contains_eager(city).contains_eager(county).contains_eager(state))  # type: ignore[arg-type]
        .order_by(
            col(Election.name),
            col(Election.election_id),
            col(Precinct.precinct_name),
            col(Precinct.precinct_id),
        )
    )
    if manager_id is not None:
        query = (
            query.join(Account, col(Account.user_id) == manager_id)
            .outerjoin(
                ManagerAssignment,
                (
                    col(ManagerAssignment.election_id)
                    == col(ElectionPrecinct.election_id)
                )
                & (col(ManagerAssignment.manager_account_id) == col(Account.user_id)),
            )
            .where(
                func.coalesce(ManagerAssignment.precinct_id, Account.precinct_id)
                == col(ElectionPrecinct.precinct_id)
            )
        )
    if ungenerated_only:
        retained = select(Ballot.ballot_id).where(
            col(Ballot.election_id) == col(ElectionPrecinct.election_id),
            col(Ballot.precinct_id) == col(ElectionPrecinct.precinct_id),
        )
        query = query.where(
            col(Election.start_date) > func.utc_timestamp(6), ~retained.exists()
        )
    if election_name:
        query = query.where(
            func.locate(election_name.lower(), func.lower(Election.name)) > 0
        )
    if precinct_search:
        location = func.concat_ws(
            ", ",
            Precinct.precinct_name,
            City.city_name,
            County.county_name,
            State.state_name,
        )
        query = query.where(
            func.locate(precinct_search.lower(), func.lower(location)) > 0
        )
    return DBService.execute(query).all()


def lock_election(election_id: int) -> Election:
    """Lock the election inside the caller's transaction and return its row."""
    election = DBService.execute(
        select(Election)
        .where(col(Election.election_id) == election_id)
        .with_for_update()
    ).first()
    if election is None:
        raise ValueError("Election does not exist")
    return cast(Election, election)


def database_utc_now() -> datetime:
    """Read UTC time from the database after acquiring transaction locks."""
    return cast(datetime, DBService.execute(select(func.utc_timestamp(6))).one())


def retained_ballot_exists(
    election_id: int, *, precinct_id: int | None = None, race_id: int | None = None
) -> bool:
    """True if a ballot row exists for this election (optional precinct)."""
    from models.elections.ballot import Ballot

    query = select(Ballot.ballot_id).where(col(Ballot.election_id) == election_id)
    if precinct_id is not None:
        query = query.where(col(Ballot.precinct_id) == precinct_id)
    # race_id kept for callers; any election ballot freezes sources after start
    _ = race_id
    return DBService.execute(query.limit(1).with_for_update()).first() is not None


def positive_id(value: int) -> int:
    if type(value) is not int or not 0 < value <= 2_147_483_647:
        raise ValueError("An existing positive ID is required")
    return value


def lock_source_election(election_id: int, actor_user_id: int) -> Election:
    election = lock_election(election_id)
    if locked_account_role(actor_user_id, active_only=True) != "Administrator":
        raise PermissionError("An approved Administrator session is required")
    return election


def locked_account_role(account_id: int, *, active_only: bool = False) -> str | None:
    query = (
        select(Role.role_name)
        .select_from(Account)
        .join(Account.role)  # type: ignore[arg-type]
        .where(col(Account.user_id) == positive_id(account_id))
    )
    if active_only:
        query = query.where(
            col(Account.account_status) == "Approved",
            col(Account.must_change_password).is_(False),
        )
    return DBService.execute(query.with_for_update()).first()


def require_editable_sources(
    election: Election, *, race_id: int | None = None, precinct_id: int | None = None
) -> None:
    if database_utc_now() >= election.start_date and retained_ballot_exists(
        election.election_id, precinct_id=precinct_id, race_id=race_id
    ):
        raise ValueError("Ballot sources are frozen after the election starts")


def require_participation(election_id: int, precinct_id: int) -> None:
    if (
        DBService.execute(
            select(ElectionPrecinct)
            .where(
                col(ElectionPrecinct.election_id) == election_id,
                col(ElectionPrecinct.precinct_id) == precinct_id,
            )
            .with_for_update()
        ).first()
        is None
    ):
        raise ValueError("Precinct does not participate in this election")


def require_authorized_pair(
    actor_user_id: int,
    election_id: int,
    precinct_id: int,
    *,
    required_role: str | None = None,
    lock: bool = True,
) -> tuple[Election, Precinct]:
    role = role_for(actor_user_id, lock=lock)
    if required_role and role != required_role:
        raise BallotAccessError("Access denied for this account")
    pair = (
        lock_pair(election_id, precinct_id)
        if lock
        else read_pair(election_id, precinct_id)
    )
    if role == "Poll Manager":
        check_assignment(actor_user_id, election_id, precinct_id, lock=lock)
    return pair
