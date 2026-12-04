"""Typed voter queries; find page IDs before loading safe display columns."""

from dataclasses import dataclass, field, fields
from datetime import UTC, date, datetime
from models.users.account import Account
from models.users.address import Address as Address
from models.dbservice import DBService
from models.geographic import (
    City as City,
    County as County,
    Precinct as Precinct,
    State as State,
)
from models.users.role import Role as Role
from models.users.user import User as User
from sqlmodel import col, func, literal, select
from typing import Any

PAGE_SIZE = 50
VOTER_ROLE = "Voter"
DEFAULT_SORT = "name"
DEFAULT_DIRECTION = "asc"
SORT_DIRECTIONS = {"asc": "ASC", "desc": "DESC"}
SORT_COLUMNS = {
    "voter_id": col(Account.user_id),
    "name": col(User.name),
    "zip": col(Address.zip_code),
    "precinct": col(Precinct.precinct_name),
    "status": col(Account.account_status),
}
_NULLABLE_SORTS = {"zip", "precinct"}
_SORT_JOINS = {"zip": {"ad"}, "precinct": {"p"}}
GEOGRAPHY_LEVELS = ("state", "county", "city", "precinct")


@dataclass
class VoterSearchCriteria:
    """Validated search criteria. None means the criterion is not applied."""

    name: str | None = None
    voter_id: int | None = None
    min_age: int | None = None
    max_age: int | None = None
    state_id: int | None = None
    county_id: int | None = None
    city_id: int | None = None
    zip: str | None = None
    precinct_id: int | None = None
    status: str | None = None

    @property
    def is_filtered(self) -> bool:
        return any(getattr(self, f.name) is not None for f in fields(self))

    def as_params(self) -> dict[str, str]:
        """Applied criteria as strings, for building URLs and audit summaries."""
        return {
            f.name: str(value)
            for f in fields(self)
            if (value := getattr(self, f.name)) is not None
        }


@dataclass
class VoterSummary:
    """One row of the results list (UC04-FR06)."""

    voter_id: int
    name: str
    zip: str | None
    precinct: str | None
    status: str


@dataclass
class VoterPage:
    voters: list[VoterSummary] = field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = PAGE_SIZE
    sort: str = DEFAULT_SORT
    direction: str = DEFAULT_DIRECTION

    @property
    def pages(self) -> int:
        return max(1, (self.total + self.page_size - 1) // self.page_size)

    @property
    def first(self) -> int:
        return (self.page - 1) * self.page_size + 1 if self.voters else 0

    @property
    def last(self) -> int:
        return self.first + len(self.voters) - 1 if self.voters else 0


@dataclass
class GeographyOption:
    """One dropdown choice. `group` names its parent, for <optgroup> labels."""

    id: int
    label: str
    group: str = ""


@dataclass
class GeographyOptions:
    states: list[GeographyOption] = field(default_factory=list)
    counties: list[GeographyOption] = field(default_factory=list)
    cities: list[GeographyOption] = field(default_factory=list)
    precincts: list[GeographyOption] = field(default_factory=list)


@dataclass
class VoterProfile:
    """Everything the profile page may show. Callers decide what each role sees.

    Identification documents are deliberately not loaded at all.
    """

    voter_id: int
    name: str
    dob: date | None
    street: str | None
    city: str | None
    county: str | None
    state: str | None
    zip: str | None
    zip_plus4: str | None
    precinct: str | None
    status: str
    email: str
    phone: str | None
    carrier: str | None


def age_on(dob: date, today: date) -> int:
    """Whole years from dob to today."""
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


def years_before(day: date, years: int) -> date:
    """The same calendar day `years` earlier; Feb 29 falls back to Feb 28."""
    try:
        return day.replace(year=day.year - years)
    except ValueError:
        return day.replace(year=day.year - years, day=28)


def voter_query(joins: set[str], *columns: Any) -> Any:
    """Build a voter query with the requested geography joins."""
    if joins - {"ad", "ci", "co", "p", "st"}:
        raise ValueError("Unknown geography join")
    needed = set(joins)
    if "st" in needed:
        needed.add("co")
    if "co" in needed:
        needed.add("ci")
    if "ci" in needed:
        needed.add("ad")
    query = select(*columns).select_from(Account).join(Account.role).join(Account.user)
    for key, relationship in (
        ("ad", Account.address),
        ("ci", Address.city),
        ("co", City.county),
        ("st", County.state),
        ("p", Account.precinct),
    ):
        if key in needed:
            query = query.outerjoin(relationship)
    return query


def geography_parents(level: str, unit_id: int) -> dict[str, int] | None:
    queries: dict[str, Any] = {
        "state": select(col(State.state_id)).where(col(State.state_id) == unit_id),
        "county": select(col(County.county_id), col(County.state_id)).where(
            col(County.county_id) == unit_id
        ),
        "city": select(col(City.city_id), col(City.county_id), col(County.state_id))
        .join(City.county)  # type: ignore[arg-type]
        .where(col(City.city_id) == unit_id),
        "precinct": select(
            col(Precinct.precinct_id),
            col(Precinct.city_id),
            col(City.county_id),
            col(County.state_id),
        )
        .select_from(Precinct)
        .join(Precinct.city)  # type: ignore[arg-type]
        .join(City.county)  # type: ignore[arg-type]
        .where(col(Precinct.precinct_id) == unit_id),
    }
    if level not in queries:
        raise ValueError(f"Unknown geography level: {level}")
    with DBService.transaction():
        row = DBService.execute(queries[level]).first()
        if level == "state":
            return {"state_id": int(row)} if row is not None else None
        return dict(row._mapping) if row else None


def geography_options() -> GeographyOptions:
    queries: dict[str, Any] = {
        "states": select(
            col(State.state_id).label("id"),
            col(State.state_name).label("label"),
            literal("").label("group"),
        ).order_by(col(State.state_name), col(State.state_id)),
        "counties": select(
            col(County.county_id).label("id"),
            col(County.county_name).label("label"),
            col(State.state_name).label("group"),
        )
        .select_from(County)
        .join(County.state)  # type: ignore[arg-type]
        .order_by(
            col(State.state_name), col(County.county_name), col(County.county_id)
        ),
        "cities": select(
            col(City.city_id).label("id"),
            col(City.city_name).label("label"),
            func.concat(
                col(County.county_name), " County, ", col(State.state_code)
            ).label("group"),
        )
        .select_from(City)
        .join(City.county)  # type: ignore[arg-type]
        .join(County.state)  # type: ignore[arg-type]
        .order_by(
            col(State.state_code),
            col(County.county_name),
            col(City.city_name),
            col(City.city_id),
        ),
        "precincts": select(
            col(Precinct.precinct_id).label("id"),
            col(Precinct.precinct_name).label("label"),
            func.concat(col(City.city_name), ", ", col(State.state_code)).label(
                "group"
            ),
        )
        .select_from(Precinct)
        .join(Precinct.city)  # type: ignore[arg-type]
        .join(City.county)  # type: ignore[arg-type]
        .join(County.state)  # type: ignore[arg-type]
        .order_by(
            col(State.state_code),
            col(City.city_name),
            col(Precinct.precinct_name),
            col(Precinct.precinct_id),
        ),
    }
    return GeographyOptions(
        **{
            name: [
                GeographyOption(**row._mapping)
                for row in DBService.execute(query).all()
            ]
            for name, query in queries.items()
        }
    )


def get_voter_profile(voter_id: int) -> VoterProfile | None:
    query = voter_query(
        {"ad", "ci", "co", "st", "p"},
        col(Account.user_id).label("voter_id"),
        User.name,
        User.dob,
        Address.street,
        col(City.city_name).label("city"),
        col(County.county_name).label("county"),
        col(State.state_code).label("state"),
        col(Address.zip_code).label("zip"),
        Address.zip_plus4,
        col(Precinct.precinct_name).label("precinct"),
        col(Account.account_status).label("status"),
        User.email,
        User.phone,
        User.carrier,
    )
    with DBService.transaction():
        row = DBService.execute(
            query.where(
                col(Role.role_name) == VOTER_ROLE, col(Account.user_id) == voter_id
            )
        ).first()
        return VoterProfile(**row._mapping) if row else None


def search_conditions(
    criteria: VoterSearchCriteria, today: date
) -> tuple[list[Any], set[str]]:
    """Return filter predicates and the joins they need."""
    conditions: list[Any] = [col(Role.role_name) == VOTER_ROLE]
    joins: set[str] = set()
    if criteria.name is not None:
        conditions.append(
            func.locate(func.lower(criteria.name), func.lower(User.name)) > 0
        )
    if criteria.voter_id is not None:
        conditions.append(col(Account.user_id) == criteria.voter_id)
    if criteria.min_age is not None:
        conditions.append(col(User.dob) <= years_before(today, criteria.min_age))
    if criteria.max_age is not None:
        conditions.append(col(User.dob) > years_before(today, criteria.max_age + 1))
    for value, column, join in (
        (criteria.state_id, col(County.state_id), "co"),
        (criteria.county_id, col(City.county_id), "ci"),
        (criteria.city_id, col(Address.city_id), "ad"),
        (criteria.zip, col(Address.zip_code), "ad"),
        (criteria.precinct_id, col(Account.precinct_id), None),
        (criteria.status, col(Account.account_status), None),
    ):
        if value is not None:
            conditions.append(column == value)
            if join:
                joins.add(join)
    return conditions, joins


def search_order(sort: str, direction: str) -> tuple[list[Any], set[str]]:
    """Return stable sort terms and the joins they need."""
    if sort not in SORT_COLUMNS or direction not in SORT_DIRECTIONS:
        raise ValueError("Unsupported sort column or direction")
    column = SORT_COLUMNS[sort]
    terms: list[Any] = [column.is_(None)] if sort in _NULLABLE_SORTS else []
    terms.append(column.asc() if direction == "asc" else column.desc())
    if sort != "voter_id":
        tie = col(User.user_id) if sort == "name" else col(Account.user_id)
        terms.append(tie.asc() if direction == "asc" else tie.desc())
    return terms, set(_SORT_JOINS.get(sort, ()))


def search_voters(
    criteria: VoterSearchCriteria,
    *,
    page: int = 1,
    sort: str = DEFAULT_SORT,
    direction: str = DEFAULT_DIRECTION,
    today: date | None = None,
) -> VoterPage:
    order, sort_joins = search_order(sort, direction)
    conditions, filter_joins = search_conditions(
        criteria, today or datetime.now(UTC).date()
    )
    with DBService.transaction():
        total = DBService.execute(
            voter_query(filter_joins, func.count()).where(*conditions)
        ).one()
        page = max(1, min(page, max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)))
        voter_ids = DBService.execute(
            voter_query(filter_joins | sort_joins, Account.user_id)
            .where(*conditions)
            .order_by(*order)
            .limit(PAGE_SIZE)
            .offset((page - 1) * PAGE_SIZE)
        ).all()
        voters = []
        if voter_ids:
            rows = DBService.execute(
                voter_query(
                    {"ad", "p"},
                    col(Account.user_id).label("voter_id"),
                    User.name,
                    col(Address.zip_code).label("zip"),
                    col(Precinct.precinct_name).label("precinct"),
                    col(Account.account_status).label("status"),
                ).where(col(Account.user_id).in_(voter_ids))
            ).all()
            by_id = {row.voter_id: VoterSummary(**row._mapping) for row in rows}
            voters = [
                by_id[identifier] for identifier in voter_ids if identifier in by_id
            ]
    return VoterPage(
        voters=voters, total=total, page=page, sort=sort, direction=direction
    )
