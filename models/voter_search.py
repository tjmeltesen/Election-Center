"""Read-only voter search queries (UC04) and the data used to render them.

Criteria arrive here already validated and typed (see
services/security/searchValidation.py). Every submitted value is passed as a
%s parameter; column names and joins only ever come from the fixed maps below.

Performance (UC04-NFR04): a search joins only the tables its filters and sort
need, and finds the page's 50 voter IDs before loading their display columns,
so the database never builds and sorts full rows for every voter.
"""

from dataclasses import dataclass, field, fields
from datetime import date

from models.dbservice import DBService

PAGE_SIZE = 50
VOTER_ROLE = "Voter"

# Sortable list columns -> fixed SQL expressions. Never interpolate user input.
SORT_COLUMNS: dict[str, str] = {
    "voter_id": "acc.user_id",
    "name": "ur.name",
    "zip": "ad.zip",
    "precinct": "p.precinct_name",
    "status": "acc.account_status",
}
# Columns that can be empty; only these need the "empty values last" guard,
# which would otherwise stop MySQL from reading an index in sorted order.
_NULLABLE_SORTS = {"zip", "precinct"}
# Tie-breaker per sort. ur.user_id equals acc.user_id; naming it lets the
# (name, user_id) index supply the whole ORDER BY.
_TIE_BREAKERS = {"name": "ur.user_id"}
_SORT_JOINS: dict[str, tuple[str, ...]] = {"zip": ("ad",), "precinct": ("p",)}
DEFAULT_SORT = "name"
SORT_DIRECTIONS = {"asc": "ASC", "desc": "DESC"}
DEFAULT_DIRECTION = "asc"

# Every voter has an account and a user_record. Address, geography and
# precinct are optional, so they are LEFT JOINed and only when needed.
_BASE_FROM = (
    "FROM account AS acc "
    "JOIN role AS r ON r.role_id = acc.role_id "
    "JOIN user_record AS ur ON ur.user_id = acc.user_id"
)
# In dependency order: a join may use aliases from the joins before it.
_OPTIONAL_JOINS = {
    "ad": "LEFT JOIN address AS ad ON ad.user_id = acc.user_id",
    "ci": "LEFT JOIN city AS ci ON ci.city_id = ad.city_id",
    "co": "LEFT JOIN county AS co ON co.county_id = ci.county_id",
    "p": "LEFT JOIN precinct AS p ON p.precinct_id = acc.precinct_id",
}
_JOIN_REQUIRES = {"ci": {"ad"}, "co": {"ad", "ci"}}

# The full join, used for a single profile.
_SEARCH_FROM = (
    "FROM account AS acc "
    "JOIN role AS r ON r.role_id = acc.role_id "
    "JOIN user_record AS ur ON ur.user_id = acc.user_id "
    "LEFT JOIN address AS ad ON ad.user_id = acc.user_id "
    "LEFT JOIN city AS ci ON ci.city_id = ad.city_id "
    "LEFT JOIN county AS co ON co.county_id = ci.county_id "
    "LEFT JOIN state AS st ON st.state_id = co.state_id "
    "LEFT JOIN precinct AS p ON p.precinct_id = acc.precinct_id"
)
# Only the five list columns are selected, so sensitive fields (email, phone,
# DOB, identification) can never reach the results list (UC04-NFR06).
_LIST_COLUMNS = (
    "SELECT acc.user_id AS voter_id, ur.name, ad.zip, "
    "p.precinct_name AS precinct, acc.account_status AS status"
)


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


GEOGRAPHY_LEVELS = ("state", "county", "city", "precinct")

# Each level's id -> the ids of the levels above it. Fixed SQL per level.
_GEOGRAPHY_PARENTS: dict[str, str] = {
    "state": "SELECT st.state_id FROM state AS st WHERE st.state_id = %s",
    "county": (
        "SELECT co.county_id, co.state_id FROM county AS co WHERE co.county_id = %s"
    ),
    "city": (
        "SELECT ci.city_id, ci.county_id, co.state_id FROM city AS ci "
        "JOIN county AS co ON co.county_id = ci.county_id WHERE ci.city_id = %s"
    ),
    "precinct": (
        "SELECT p.precinct_id, p.city_id, ci.county_id, co.state_id "
        "FROM precinct AS p JOIN city AS ci ON ci.city_id = p.city_id "
        "JOIN county AS co ON co.county_id = ci.county_id WHERE p.precinct_id = %s"
    ),
}


def geography_parents(level: str, unit_id: int) -> dict[str, int] | None:
    """The unit's own id and its parents' ids (e.g. city -> county_id, state_id).

    None when the unit does not exist.
    """
    query = _GEOGRAPHY_PARENTS.get(level)
    if query is None:
        raise ValueError(f"Unknown geography level: {level}")
    row = DBService.get_row(query, (unit_id,))
    return {key: int(value) for key, value in row.items()} if row else None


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


def geography_options() -> GeographyOptions:
    """Every state, county, city and precinct for the search dropdowns.

    Children are grouped under their parent so same-named units (two
    "Washington" counties, say) can be told apart without JavaScript.
    """
    states = DBService.get_rows(
        "SELECT state_id AS id, state_name AS label, '' AS `group` "
        "FROM state ORDER BY state_name, state_id"
    )
    counties = DBService.get_rows(
        "SELECT co.county_id AS id, co.county_name AS label, st.state_name AS `group` "
        "FROM county AS co JOIN state AS st ON st.state_id = co.state_id "
        "ORDER BY st.state_name, co.county_name, co.county_id"
    )
    cities = DBService.get_rows(
        "SELECT ci.city_id AS id, ci.city_name AS label, "
        "CONCAT(co.county_name, ' County, ', st.state_code) AS `group` "
        "FROM city AS ci JOIN county AS co ON co.county_id = ci.county_id "
        "JOIN state AS st ON st.state_id = co.state_id "
        "ORDER BY st.state_code, co.county_name, ci.city_name, ci.city_id"
    )
    precincts = DBService.get_rows(
        "SELECT p.precinct_id AS id, p.precinct_name AS label, "
        "CONCAT(ci.city_name, ', ', st.state_code) AS `group` "
        "FROM precinct AS p JOIN city AS ci ON ci.city_id = p.city_id "
        "JOIN county AS co ON co.county_id = ci.county_id "
        "JOIN state AS st ON st.state_id = co.state_id "
        "ORDER BY st.state_code, ci.city_name, p.precinct_name, p.precinct_id"
    )
    return GeographyOptions(
        states=[GeographyOption(**row) for row in states],
        counties=[GeographyOption(**row) for row in counties],
        cities=[GeographyOption(**row) for row in cities],
        precincts=[GeographyOption(**row) for row in precincts],
    )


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


def get_voter_profile(voter_id: int) -> VoterProfile | None:
    """One voter's profile; None when missing or not a Voter account."""
    row = DBService.get_row(
        "SELECT acc.user_id AS voter_id, ur.name, ur.dob, ad.street, "
        "ci.city_name AS city, co.county_name AS county, st.state_code AS state, "
        "ad.zip, ad.zip_plus4, p.precinct_name AS precinct, "
        "acc.account_status AS status, ur.email, ur.phone, ur.carrier "
        f"{_SEARCH_FROM} WHERE r.role_name = %s AND acc.user_id = %s",
        (VOTER_ROLE, voter_id),
    )
    return VoterProfile(**row) if row is not None else None


def age_on(dob: date, today: date) -> int:
    """Whole years from dob to today."""
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


def years_before(day: date, years: int) -> date:
    """The same calendar day `years` earlier; Feb 29 falls back to Feb 28."""
    try:
        return day.replace(year=day.year - years)
    except ValueError:
        return day.replace(year=day.year - years, day=28)


def _from(joins: set[str]) -> str:
    """The base FROM plus the requested optional joins (and what they rely on)."""
    needed = set(joins)
    for alias in joins:
        needed |= _JOIN_REQUIRES.get(alias, set())
    unknown = needed - _OPTIONAL_JOINS.keys()
    if unknown:
        raise ValueError(f"Unknown join: {sorted(unknown)}")
    extra = [sql for alias, sql in _OPTIONAL_JOINS.items() if alias in needed]
    return " ".join([_BASE_FROM, *extra])


def _search_filter(
    criteria: VoterSearchCriteria, today: date
) -> tuple[str, tuple[object, ...], set[str]]:
    """Build the WHERE clause and the joins it needs.

    All criteria are combined with AND (UC04-FR03).
    """
    conditions = ["r.role_name = %s"]
    parameters: list[object] = [VOTER_ROLE]
    joins: set[str] = set()

    if criteria.name is not None:
        # LOCATE treats %, _ and backslashes literally, unlike a LIKE pattern.
        conditions.append("LOCATE(LOWER(%s), LOWER(ur.name)) > 0")
        parameters.append(criteria.name)
    if criteria.voter_id is not None:
        conditions.append("acc.user_id = %s")
        parameters.append(criteria.voter_id)
    # Ages become DOB bounds so the dob column itself is compared (index friendly).
    # Someone is at least N years old when born on or before today minus N years.
    if criteria.min_age is not None:
        conditions.append("ur.dob <= %s")
        parameters.append(years_before(today, criteria.min_age))
    # ...and at most N years old when born after today minus (N + 1) years.
    if criteria.max_age is not None:
        conditions.append("ur.dob > %s")
        parameters.append(years_before(today, criteria.max_age + 1))
    # Each geography level is checked one join below it, so no extra lookups:
    # the state is on the county row, the county is on the city row.
    if criteria.state_id is not None:
        conditions.append("co.state_id = %s")
        parameters.append(criteria.state_id)
        joins.add("co")
    if criteria.county_id is not None:
        conditions.append("ci.county_id = %s")
        parameters.append(criteria.county_id)
        joins.add("ci")
    if criteria.city_id is not None:
        conditions.append("ad.city_id = %s")
        parameters.append(criteria.city_id)
        joins.add("ad")
    if criteria.zip is not None:
        conditions.append("ad.zip = %s")
        parameters.append(criteria.zip)
        joins.add("ad")
    if criteria.precinct_id is not None:
        conditions.append("acc.precinct_id = %s")
        parameters.append(criteria.precinct_id)
    if criteria.status is not None:
        conditions.append("acc.account_status = %s")
        parameters.append(criteria.status)

    return f" WHERE {' AND '.join(conditions)}", tuple(parameters), joins


def _order_clause(sort: str, direction: str) -> tuple[str, set[str]]:
    """Sort over all matches before paging (UC04-FR07); empty values last.

    Returns the ORDER BY and the joins the sort column needs.
    """
    column = SORT_COLUMNS.get(sort)
    sql_direction = SORT_DIRECTIONS.get(direction)
    if column is None or sql_direction is None:
        raise ValueError("Unsupported sort column or direction")
    # A user_id tie-breaker means pages never overlap or skip rows.
    tie_breaker = _TIE_BREAKERS.get(sort, "acc.user_id")
    terms = [f"{column} {sql_direction}"]
    if sort in _NULLABLE_SORTS:
        terms.insert(0, f"({column} IS NULL)")
    if column != "acc.user_id":
        terms.append(f"{tie_breaker} {sql_direction}")
    return f" ORDER BY {', '.join(terms)}", set(_SORT_JOINS.get(sort, ()))


def search_voters(
    criteria: VoterSearchCriteria,
    *,
    page: int = 1,
    sort: str = DEFAULT_SORT,
    direction: str = DEFAULT_DIRECTION,
    today: date | None = None,
) -> VoterPage:
    """Read one sorted page of matching voter summaries and the total count."""
    order_clause, sort_joins = _order_clause(sort, direction)
    where_clause, parameters, filter_joins = _search_filter(
        criteria, today or date.today()
    )

    count_row = DBService.get_row(
        f"SELECT COUNT(*) AS total {_from(filter_joins)}{where_clause}", parameters
    )
    if count_row is None:
        raise RuntimeError("Voter count query returned no result")
    total = int(count_row["total"])

    last_page = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(1, min(page, last_page))

    # Step 1: just the IDs on this page, using only the joins that are needed.
    id_rows = DBService.get_rows(
        f"SELECT acc.user_id AS voter_id {_from(filter_joins | sort_joins)}"
        f"{where_clause}{order_clause} LIMIT %s OFFSET %s",
        (*parameters, PAGE_SIZE, (page - 1) * PAGE_SIZE),
    )
    voter_ids = [int(row["voter_id"]) for row in id_rows]

    # Step 2: display columns for those IDs only, kept in step 1's order.
    voters: list[VoterSummary] = []
    if voter_ids:
        placeholders = ", ".join(["%s"] * len(voter_ids))
        rows = DBService.get_rows(
            f"{_LIST_COLUMNS} {_from({'ad', 'p'})} "
            f"WHERE acc.user_id IN ({placeholders})",
            tuple(voter_ids),
        )
        by_id = {int(row["voter_id"]): VoterSummary(**row) for row in rows}
        voters = [by_id[voter_id] for voter_id in voter_ids if voter_id in by_id]

    return VoterPage(
        voters=voters,
        total=total,
        page=page,
        sort=sort,
        direction=direction,
    )
