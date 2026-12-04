"""UC01 precinct management: profiles, ZIP+4 coverage, links, and eligibility."""

from models.precincts.assignment import (
    EligibilitySnapshot,
    assign_voter,
    is_eligible,
    snapshot_started,
)
from models.precincts.coverage import ZipCoverage
from models.precincts.errors import PrecinctError
from models.precincts.links import (
    PrecinctConstituency,
    assign_manager,
    precinct_managers,
    unassign_manager,
)
from models.precincts.profile import PrecinctProfile
from models.precincts.zip_codes import ZipRange, parse_zip_range

__all__ = [
    "EligibilitySnapshot",
    "PrecinctConstituency",
    "PrecinctError",
    "PrecinctProfile",
    "ZipCoverage",
    "ZipRange",
    "assign_manager",
    "assign_voter",
    "is_eligible",
    "parse_zip_range",
    "precinct_managers",
    "snapshot_started",
    "unassign_manager",
]
