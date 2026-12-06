from __future__ import annotations

from dataclasses import dataclass, field

from sqlmodel import col, func, select

from models.auditing.audit import Audit
from models.dbservice import DBService
from models.elections.election import Election
from models.elections.election_precinct import ElectionPrecinct
from models.geographic.city import City
from models.geographic.constituency import Constituency
from models.geographic.precinct import Precinct
from models.precincts import (
    PrecinctConstituency,
    PrecinctError,
    PrecinctProfile,
    ZipCoverage,
    ZipRange,
    assign_manager,
    precinct_managers,
    snapshot_started,
    unassign_manager,
)
from models.precincts.links import poll_manager_role_id
from models.precincts.rules import database_now
from models.users.account import Account
from models.users.role import Role
from models.users.user import User
from services.internal.geographyService import city_choices


def administrator(session_token: str | None) -> int:
    """Return the signed-in Administrator's account ID or raise PermissionError."""
    return Audit.resolve_actor(session_token, allowed_roles=("Administrator",))


@dataclass(frozen=True)
class PrecinctRow:
    precinct: Precinct
    city_name: str
    profile: PrecinctProfile | None
    covered_codes: int
    voters: int
    managers: int

    @property
    def complete(self) -> bool:
        return self.profile is not None and self.covered_codes > 0


@dataclass
class PrecinctDetail:
    precinct: Precinct
    city_name: str
    profile: PrecinctProfile | None
    coverage: list[ZipRange]
    links: list[tuple[PrecinctConstituency, str]]
    managers: list[tuple[int, str]]
    voters: int
    elections: list[tuple[Election, str]]
    frozen: bool
    constituency_choices: list[tuple[int, str]] = field(default_factory=list)
    manager_choices: list[tuple[int, str]] = field(default_factory=list)


def _voter_counts() -> dict[int, int]:
    rows = DBService.execute(
        select(Account.precinct_id, func.count())
        .join(Role, col(Role.role_id) == col(Account.role_id))
        .where(col(Role.role_name) == "Voter", col(Account.precinct_id).is_not(None))
        .group_by(col(Account.precinct_id))
    ).all()
    return {row[0]: row[1] for row in rows}


def unassigned_voters() -> int:
    """Voters whose ZIP+4 no precinct covers; they are ineligible (UC01-A3)."""
    return int(
        DBService.execute(
            select(func.count())
            .select_from(Account)
            .join(Role, col(Role.role_id) == col(Account.role_id))
            .where(col(Role.role_name) == "Voter", col(Account.precinct_id).is_(None))
        ).one()
    )


def list_precincts() -> list[PrecinctRow]:
    snapshot_started()
    cities = {city.city_id: city.city_name for city in City.get_all()}
    profiles = {
        profile.precinct_id: profile
        for profile in DBService.execute(select(PrecinctProfile)).all()
    }
    coverage = dict(
        DBService.execute(
            select(ZipCoverage.precinct_id, func.count()).group_by(
                col(ZipCoverage.precinct_id)
            )
        ).all()
    )
    managers = dict(
        DBService.execute(
            select(Account.precinct_id, func.count())
            .where(
                col(Account.role_id) == poll_manager_role_id(),
                col(Account.precinct_id).is_not(None),
            )
            .group_by(col(Account.precinct_id))
        ).all()
    )
    voters = _voter_counts()
    return [
        PrecinctRow(
            precinct=precinct,
            city_name=cities.get(precinct.city_id, ""),
            profile=profiles.get(precinct.precinct_id),
            covered_codes=coverage.get(precinct.precinct_id, 0),
            voters=voters.get(precinct.precinct_id, 0),
            managers=managers.get(precinct.precinct_id, 0),
        )
        for precinct in Precinct.get_all()
    ]


def precinct_detail(precinct_id: int) -> PrecinctDetail | None:
    precinct = Precinct.get_by_id(precinct_id)
    if precinct is None:
        return None
    snapshot_started()
    city = City.get_by_id(precinct.city_id)
    constituencies = {
        item.constituency_id: item.constituency_name for item in Constituency.get_all()
    }
    now = database_now()
    elections = DBService.execute(
        select(Election)
        .join(
            ElectionPrecinct,
            col(ElectionPrecinct.election_id) == col(Election.election_id),
        )
        .where(col(ElectionPrecinct.precinct_id) == precinct_id)
        .order_by(col(Election.start_date))
    ).all()
    phases = [
        (
            election,
            (
                "Scheduled"
                if now < election.start_date
                else "Underway" if now < election.end_date else "Ended"
            ),
        )
        for election in elections
    ]
    return PrecinctDetail(
        precinct=precinct,
        city_name=city.city_name if city else "",
        profile=PrecinctProfile.get_by_precinct(precinct_id),
        coverage=ZipCoverage.ranges_for(precinct_id),
        links=[
            (link, constituencies.get(link.constituency_id, ""))
            for link in PrecinctConstituency.for_precinct(precinct_id)
        ],
        managers=precinct_managers(precinct_id),
        voters=_voter_counts().get(precinct_id, 0),
        elections=phases,
        frozen=any(phase == "Underway" for _, phase in phases),
        constituency_choices=sorted(
            constituencies.items(), key=lambda item: (item[1], item[0])
        ),
        manager_choices=_manager_choices(precinct_id),
    )


def _manager_choices(precinct_id: int) -> list[tuple[int, str]]:
    """Poll Managers not already managing this precinct."""
    rows = DBService.execute(
        select(Account.user_id, User.name, Account.precinct_id)
        .join(User, col(User.user_id) == col(Account.user_id))
        .where(
            col(Account.role_id) == poll_manager_role_id(),
            col(Account.account_status) == "Approved",
        )
        .order_by(col(User.name), col(Account.user_id))
    ).all()
    return [
        (row[0], row[1] + (" (moves from another precinct)" if row[2] else ""))
        for row in rows
        if row[2] != precinct_id
    ]


def precinct_choices() -> list[tuple[int, str]]:
    cities = {city.city_id: city.city_name for city in City.get_all()}
    return sorted(
        (
            (
                precinct.precinct_id,
                f"{precinct.precinct_name} ({cities.get(precinct.city_id, '')})",
            )
            for precinct in Precinct.get_all()
        ),
        key=lambda item: (item[1], item[0]),
    )


def set_manager_precinct(
    actor_user_id: int, manager_id: int, precinct_id: int | None
) -> str:
    if precinct_id is not None:
        changed = assign_manager(precinct_id, manager_id, actor_user_id=actor_user_id)
        return "assigned" if changed else "unchanged"
    account = Account.get_by_id(manager_id)
    if account is None or account.role_id != poll_manager_role_id():
        raise PrecinctError(
            {"manager_id": "Only accounts with the Poll Manager role can be assigned"}
        )
    if account.precinct_id is None:
        return "unchanged"
    unassign_manager(account.precinct_id, manager_id, actor_user_id=actor_user_id)
    return "unassigned"


def create_precinct(
    actor_user_id: int, city_id: int | None, name: str, profile: dict[str, object]
) -> Precinct:
    """Create a precinct with its profile atomically; any error saves nothing."""
    from models.geographic.errors import GeographyValidationError

    errors: dict[str, str] = {}
    if city_id is None:
        errors["city_id"] = "Select a city"
    if not " ".join(name.split()):
        errors["precinct_name"] = "This field is required"
    try:
        PrecinctProfile.validate_fields(profile)
    except PrecinctError as error:
        errors.update(error.errors)
    if errors:
        raise PrecinctError(errors)
    assert city_id is not None
    try:
        with DBService.transaction():
            precinct = Precinct.create(
                actor_user_id=actor_user_id, city_id=city_id, precinct_name=name
            )
            PrecinctProfile.save(
                precinct.precinct_id, actor_user_id=actor_user_id, **profile
            )
    except GeographyValidationError as error:
        renamed = {"name": "precinct_name", "parent_id": "city_id"}
        mapped = {renamed.get(key, key): value for key, value in error.errors.items()}
        raise PrecinctError(mapped, error.status) from None
    except ValueError as error:
        if isinstance(error, PrecinctError):
            raise
        detail = error.args[0] if error.args else None
        if isinstance(detail, dict):
            raise PrecinctError(
                {str(key): str(value) for key, value in detail.items()}
            ) from None
        raise PrecinctError({"save": "Check the precinct information."}) from None
    return precinct


def choices_for_new() -> list[tuple[int, str]]:
    return city_choices()
