import re
from dataclasses import dataclass

from models.dbservice import DBService

_IDENTIFIER = re.compile(r"^[a-z_]+$")


# one thing that can point at a geographic unit
# singular, plural = how it reads on screen, like "city" and "cities"
# table, column = where those rows are, the column holds the unit's id
@dataclass(frozen=True)
class Dependent:
    singular: str
    plural: str
    table: str
    column: str


# how many of one kind of dependent a unit has
@dataclass(frozen=True)
class DependencyCount:
    singular: str
    plural: str
    total: int

    # the count with the right word, like "1 city" or "2 cities"
    def text(self) -> str:
        return f"{self.total} {self.singular if self.total == 1 else self.plural}"


# what points at a unit of each level
# a level nothing points at is just left out
# to make something new count as a dependency, like ZIP+4 areas under a precinct,
# add one line to that level here, nothing else needs to change
GEOGRAPHY_DEPENDENTS: dict[str, tuple[Dependent, ...]] = {
    "state": (Dependent("county", "counties", "county", "state_id"),),
    "county": (Dependent("city", "cities", "city", "county_id"),),
    "city": (
        Dependent("precinct", "precincts", "precinct", "city_id"),
        Dependent(
            "electoral constituency",
            "electoral constituencies",
            "electoral_constituency",
            "city_id",
        ),
        Dependent("voter address", "voter addresses", "address", "city_id"),
    ),
    "precinct": (
        Dependent("voter", "voters", "account", "precinct_id"),
        Dependent("election", "elections", "election_precinct", "precinct_id"),
    ),
    "constituency": (
        Dependent("precinct", "precincts", "precinct", "constituency_id"),
    ),
}


# counts what depends on one unit, only the kinds that have at least one
# all the counts come back from one database trip
# the table and column names are the fixed ones above, never anything typed in
# an unknown level raises a ValueError
def count_dependencies(level: str, unit_id: int) -> list[DependencyCount]:
    if level not in GEOGRAPHY_DEPENDENTS:
        raise ValueError("Unsupported geographic level")
    dependents = GEOGRAPHY_DEPENDENTS[level]
    for dependent in dependents:
        assert _IDENTIFIER.match(dependent.table) and _IDENTIFIER.match(
            dependent.column
        )
    query = " UNION ALL ".join(
        f"SELECT {index} AS position, COUNT(*) AS total "
        f"FROM {dependent.table} WHERE {dependent.column} = %s"
        for index, dependent in enumerate(dependents)
    )
    rows = DBService.get_rows(query, (unit_id,) * len(dependents))
    totals = {int(row["position"]): int(row["total"]) for row in rows}
    return [
        DependencyCount(dependent.singular, dependent.plural, totals[index])
        for index, dependent in enumerate(dependents)
        if totals.get(index, 0) > 0
    ]
