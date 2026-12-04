"""Geography models exposed as geography.city, geography.county, and peers.

Use ``import models.geographic as geography`` to call model methods through
lowercase names. Capitalized class names and shared geography helpers are also
exported for direct imports.
"""

from dataclasses import dataclass

from models.geographic.dependencies import (
    DependencyCount,
    Dependent,
    GEOGRAPHY_DEPENDENTS,
    GEOGRAPHY_LEVELS,
    GEOGRAPHY_PARENTS,
    GEOGRAPHY_ROLES,
    count_dependencies,
    delete_geography_unit,
)
from models.geographic.errors import GeographyValidationError, geography_error
from models.geographic.city import City
from models.geographic.constituency import Constituency
from models.geographic.county import County
from models.geographic.precinct import Precinct
from models.geographic.state import State


@dataclass
class GeographyInput:
    """Raw geography form values; table inputs perform persistence validation."""

    name: str = ""
    code: str = ""
    parent_id: str = ""
    constituency_id: str | None = None


city = City
constituency = Constituency
county = County
precinct = Precinct
state = State

GEOGRAPHY_MODELS: dict[
    str, type[City] | type[Constituency] | type[County] | type[Precinct] | type[State]
] = {
    "city": city,
    "constituency": constituency,
    "county": county,
    "precinct": precinct,
    "state": state,
}

__all__ = [
    "City",
    "Constituency",
    "County",
    "DependencyCount",
    "Dependent",
    "GEOGRAPHY_DEPENDENTS",
    "GEOGRAPHY_LEVELS",
    "GEOGRAPHY_MODELS",
    "GEOGRAPHY_PARENTS",
    "GEOGRAPHY_ROLES",
    "GeographyInput",
    "GeographyValidationError",
    "Precinct",
    "State",
    "city",
    "constituency",
    "count_dependencies",
    "county",
    "delete_geography_unit",
    "geography_error",
    "precinct",
    "state",
]
