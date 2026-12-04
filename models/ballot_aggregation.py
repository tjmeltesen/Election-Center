"""Database access and transaction boundaries for precinct ballots."""

from collections.abc import Mapping
from datetime import datetime
from typing import cast

from sqlalchemy.orm import contains_eager
from sqlmodel import col, func, select, update

from models.dbservice import DBService
from models.elections.ballot import Ballot
from models.elections.candidate import Candidate
from models.elections.election import Election
from models.elections.election_precinct import ElectionPrecinct
from models.elections.manager_assignment import ManagerAssignment
from models.elections.race import Race
from models.elections.race_applicability import RaceApplicability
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
    query = select(ManagerAssignment).where(
        col(ManagerAssignment.election_id) == election_id,
        col(ManagerAssignment.manager_account_id) == actor_user_id,
    )
    assignment = DBService.execute(query.with_for_update() if lock else query).first()
    if assignment is None or assignment.precinct_id != precinct_id:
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


def source_rows(
    election: Election,
    precinct: Precinct,
    *,
    lock: bool,
) -> list[tuple[Race, Candidate | None]]:
    """Read applicable contests and candidates in ballot order."""
    query = (
        select(Race, Candidate)
        .join(
            RaceApplicability,
            (col(RaceApplicability.election_id) == col(Race.election_id))
            & (col(RaceApplicability.race_id) == col(Race.race_id)),
        )
        .outerjoin(Race.candidates)  # type: ignore[arg-type]
        .where(
            col(RaceApplicability.election_id) == election.election_id,
            col(RaceApplicability.precinct_id) == precinct.precinct_id,
        )
        .order_by(
            col(Race.display_order),
            col(Race.race_id),
            col(Candidate.display_order),
            col(Candidate.candidate_id),
        )
    )
    return DBService.execute(query.with_for_update() if lock else query).all()


def participating_pairs(
    *,
    manager_id: int | None,
    election_name: str = "",
    precinct_search: str = "",
    ungenerated_only: bool = False,
) -> list[tuple[Election, Precinct]]:
    """Read participation, optionally scoped to an assigned manager."""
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
        query = query.join(
            ManagerAssignment,
            (col(ManagerAssignment.election_id) == col(ElectionPrecinct.election_id))
            & (col(ManagerAssignment.precinct_id) == col(ElectionPrecinct.precinct_id)),
        ).where(col(ManagerAssignment.manager_account_id) == manager_id)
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


def read_ballot(
    election: Election,
    precinct: Precinct,
    *,
    lock: bool,
) -> Ballot | None:
    """Read the retained ballot under the requested locks."""
    query = select(Ballot).where(
        col(Ballot.election_id) == election.election_id,
        col(Ballot.precinct_id) == precinct.precinct_id,
    )
    return DBService.execute(query.with_for_update() if lock else query).first()


def insert_ballot(ballot: Ballot) -> Ballot:
    """Insert the retained ballot in the caller's transaction."""
    return DBService.execute(ballot)


def update_ballot(ballot_id: int, changes: Mapping[str, object]) -> None:
    """Persist changes to the retained ballot."""
    DBService.execute(
        update(Ballot).where(col(Ballot.ballot_id) == ballot_id).values(**changes)
    )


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
    """Find a retained ballot under the caller's election lock."""
    query = select(Ballot.ballot_id).where(col(Ballot.election_id) == election_id)
    if precinct_id is not None:
        query = query.where(col(Ballot.precinct_id) == precinct_id)
    if race_id is not None:
        query = query.join(
            RaceApplicability,
            (col(RaceApplicability.election_id) == Ballot.election_id)
            & (col(RaceApplicability.precinct_id) == Ballot.precinct_id),
        ).where(col(RaceApplicability.race_id) == race_id)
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
