"""Geography hierarchy, assignment counts, and dependency checks."""

from dataclasses import dataclass
from http import HTTPStatus

from sqlmodel import SQLModel, col, func, literal, select, union_all

from models.dbservice import DBService


@dataclass(frozen=True)
class Dependent:
    """A dependent table pointing to a geographic unit."""

    singular: str
    plural: str
    table: str
    column: str


@dataclass(frozen=True)
class DependencyCount:
    """Count of a dependent unit type."""

    singular: str
    plural: str
    total: int

    def text(self) -> str:
        return f"{self.total} {self.singular if self.total == 1 else self.plural}"


GEOGRAPHY_ROLES = {"Administrator"}

GEOGRAPHY_LEVELS = {
    "state": "State",
    "county": "County",
    "city": "City",
    "precinct": "Precinct",
    "constituency": "Electoral Constituency",
}

GEOGRAPHY_PARENTS = {
    "county": "state",
    "city": "county",
    "precinct": "city",
    "constituency": "city",
}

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
        Dependent("ballot", "ballots", "ballot", "precinct_id"),
    ),
    "constituency": (
        Dependent("precinct", "precincts", "precinct", "constituency_id"),
    ),
}


def count_dependencies(level: str, unit_id: int) -> list[DependencyCount]:
    """Count references to a geographic unit across its dependent tables."""
    if level not in GEOGRAPHY_DEPENDENTS:
        raise ValueError("Unsupported geographic level")
    dependents = GEOGRAPHY_DEPENDENTS[level]
    queries = [
        select(literal(index).label("position"), func.count().label("total"))
        .select_from(SQLModel.metadata.tables[dependent.table])
        .where(SQLModel.metadata.tables[dependent.table].c[dependent.column] == unit_id)
        for index, dependent in enumerate(dependents)
    ]
    totals = {
        row.position: row.total for row in DBService.execute(union_all(*queries)).all()
    }
    return [
        DependencyCount(dependent.singular, dependent.plural, totals[index])
        for index, dependent in enumerate(dependents)
        if totals.get(index, 0) > 0
    ]


def count_assigned_voters() -> dict[int, int]:
    """Count assigned Voter accounts, excluding managers and administrators."""
    from models.users.account import Account
    from models.users.role import Role

    return dict(
        DBService.execute(
            select(Account.precinct_id, func.count())
            .join(Role, col(Role.role_id) == col(Account.role_id))
            .where(
                col(Role.role_name) == "Voter", col(Account.precinct_id).is_not(None)
            )
            .group_by(col(Account.precinct_id))
        ).all()
    )


def count_assignments(level: str) -> dict[str, dict[int, int]]:
    """Count child units and single-constituency assignments in grouped queries."""
    if level not in GEOGRAPHY_LEVELS:
        raise ValueError("Unsupported geographic level")
    if level in ("state", "county", "city"):
        dependents = GEOGRAPHY_DEPENDENTS[level][: 2 if level == "city" else 1]
        result: dict[str, dict[int, int]] = {}
        for dependent in dependents:
            table = SQLModel.metadata.tables[dependent.table]
            parent = table.c[dependent.column]
            label = (
                "constituencies"
                if dependent.table == "electoral_constituency"
                else dependent.plural
            )
            result[label] = dict(
                DBService.execute(
                    select(parent, func.count()).select_from(table).group_by(parent)
                ).all()
            )
        return result

    from models.geographic.precinct import Precinct

    link_parent = (
        col(Precinct.precinct_id)
        if level == "precinct"
        else col(Precinct.constituency_id)
    )
    result = {"voters": count_assigned_voters()} if level == "precinct" else {}
    result["constituencies" if level == "precinct" else "precincts"] = dict(
        DBService.execute(
            select(link_parent, func.count())
            .where(col(Precinct.constituency_id).is_not(None))
            .group_by(link_parent)
        ).all()
    )
    return result


def require_unused_for_parent_change(level: str, unit_id: int) -> None:
    """Reject moves with any incoming foreign key; call with the unit row locked."""
    from models.geographic.errors import GeographyValidationError

    table_name = "electoral_constituency" if level == "constituency" else level
    identity = SQLModel.metadata.tables[table_name].c[f"{level}_id"]
    for table in sorted(SQLModel.metadata.tables.values(), key=lambda item: item.name):
        for key in sorted(table.foreign_keys, key=lambda item: item.parent.name):
            if key.column is not identity:
                continue
            # Locking reads see references committed while the unit lock was awaited.
            referenced = DBService.execute(
                select(key.parent)
                .where(key.parent == unit_id)
                .limit(1)
                .with_for_update()
            ).first()
            if referenced is not None:
                raise GeographyValidationError(
                    {
                        "parent_id": (
                            f"This {level} is in use by "
                            f"{table.name.replace('_', ' ')} records and cannot be moved."
                        )
                    },
                    HTTPStatus.CONFLICT,
                )


def delete_geography_unit(level: str, unit_id: int, *, actor_user_id: int) -> str:
    """Find a unit and delegate deletion and auditing to its independent model.

    Returns the deleted name. Raises ValueError for an unknown level or invalid
    ID, and GeographyValidationError when the requested unit no longer exists.
    Each table's remove method handles its own transaction and database constraints.
    """
    import models.geographic as geography
    from models.geographic.errors import GeographyValidationError

    model = geography.GEOGRAPHY_MODELS.get(level)
    if model is None:
        raise ValueError("Unsupported geographic level")
    if unit_id <= 0:
        raise ValueError("An existing geographic unit is required")
    record = model.get_by_id(unit_id)
    if record is None:
        raise GeographyValidationError(
            {"save": f"This {GEOGRAPHY_LEVELS[level].lower()} no longer exists"},
            HTTPStatus.NOT_FOUND,
        )
    return record.remove(actor_user_id=actor_user_id)
