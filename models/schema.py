"""Import the concrete table mappings before metadata or connections are used."""

from models.users.account import Account
from models.users.role import Role
from models.users.address import Address
from models.auditing.audit import Audit
from models.elections.election import Election
from models.elections.election_precinct import ElectionPrecinct
from models.elections.election_eligibility import ElectionEligibility
from models.elections.ballot import Ballot
from models.elections.candidate import Candidate
from models.elections.manager_assignment import ManagerAssignment
from models.elections.race import Race
from models.elections.race_applicability import RaceApplicability
from models.elections.results import PrecinctDeclaration, PrecinctTally
from models.geographic.state import State
from models.geographic.county import County
from models.geographic.city import City
from models.geographic.precinct import Precinct
from models.geographic.constituency import Constituency
from models.reviews.profile_request import ProfileRequest
from models.reviews.identification_evidence import IdentificationEvidence
from models.users.session import Session
from models.users.recovery import Recovery
from models.users.user import User
from models.elections.participation import ElectionParticipation
from models.precincts.assignment import EligibilitySnapshot
from models.precincts.coverage import ZipCoverage
from models.precincts.profile import PrecinctProfile
