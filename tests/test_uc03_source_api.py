"""UC03 source API and election freeze checks against MySQL."""

from collections.abc import Iterator
from datetime import datetime
import subprocess
import sys

import pytest
from sqlalchemy import text

from models.elections.candidate import Candidate
from models.elections.manager_assignment import ManagerAssignment
from models.elections.race import Race
from models.elections.race_applicability import RaceApplicability
from models.dbservice import DBService
from support.uc03 import populate_source_parents


def test_ballot_source_api_imports_in_a_fresh_process() -> None:
    subprocess.run(
        [sys.executable, "-c", "from models.elections.race import Race"],
        check=True,
    )


@pytest.mark.parametrize("field", ["start_date", "end_date"])
def test_election_inputs_reject_fractional_seconds(field: str) -> None:
    from models.elections.election import Election

    dates = {
        "start_date": datetime(2030, 1, 7, 9),
        "end_date": datetime(2030, 1, 7, 10),
    }
    dates[field] = dates[field].replace(microsecond=100_000)
    with pytest.raises(ValueError, match="whole seconds"):
        Election.create(name="Primary", **dates)
    with pytest.raises(ValueError, match="whole seconds"):
        Election(election_id=1).update(**{field: dates[field]})


def test_source_writes_require_create_fields_and_preserve_identity() -> None:
    from models.elections.election import Election
    from models.elections.election_eligibility import ElectionEligibility

    with pytest.raises(ValueError, match="start_date"):
        Election.create(name="Primary")
    with pytest.raises(ValueError, match="election_id"):
        Race.create(name="Mayor", actor_user_id=3)
    with pytest.raises(ValueError, match="election_id"):
        Race.update(1, election_id=2, actor_user_id=3)
    with pytest.raises(ValueError, match="user_id"):
        ElectionEligibility(election_id=1, user_id=1, zip_at_start="01234").update(
            user_id=2
        )


def test_election_scheduling_rejects_timezone_configuration() -> None:
    from models.elections.election import Election

    with pytest.raises(ValueError, match="scheduling_timezone"):
        Election.create(
            name="Primary",
            start_date=datetime(2099, 6, 1),
            end_date=datetime(2099, 6, 2),
            scheduling_timezone="America/New_York",
        )


@pytest.fixture
def ballot_parents(test_schema: None) -> Iterator[None]:
    """Create an election with two participating precincts and three actors."""
    from support.database import reset_test_data

    reset_test_data()
    with DBService.transaction() as session:
        populate_source_parents(session.connection())
        session.exec(
            text(
                "INSERT INTO account (user_id, role_id, account_status) "
                "SELECT 3, role_id, 'Approved' FROM role "
                "WHERE role_name = 'Administrator'"
            )
        )

    yield
    reset_test_data()


def test_authorized_source_creation_uses_validated_fields(
    ballot_parents: None,
) -> None:

    race = Race.create(election_id=1, name=" Mayor ", actor_user_id=3)
    assert (race.name, race.display_order) == ("Mayor", 0)
    with pytest.raises(PermissionError, match="Administrator"):
        Race.create(election_id=1, name="Council", actor_user_id=1)
    with pytest.raises(ValueError):
        Race.create(election_id=1, name=" ", actor_user_id=3)
    assert [item.race_id for item in Race.list_for_election(1)] == [race.race_id]


def test_shared_configuration_preserves_source_ids_and_manager_scope(
    ballot_parents: None,
) -> None:

    race = Race.create(election_id=1, name="Mayor", actor_user_id=3)
    race = Race.update(race.race_id, name="City Mayor", actor_user_id=3)
    first = Candidate.create(
        race_id=race.race_id,
        name="Taylor",
        display_order=5,
        actor_user_id=3,
    )
    second = Candidate.create(race_id=race.race_id, name="Morgan", actor_user_id=3)
    assert (
        Candidate.update(
            first.candidate_id, name="Cameron", actor_user_id=3
        ).candidate_id
        == first.candidate_id
    )
    assert [row.name for row in Candidate.list_for_race_id(race.race_id)] == [
        second.name,
        "Cameron",
    ]
    link = dict(election_id=1, precinct_id=1, race_id=race.race_id)
    RaceApplicability.create(**link, actor_user_id=3)
    with pytest.raises(ValueError, match="election"):
        RaceApplicability.create(
            election_id=2,
            precinct_id=2,
            race_id=race.race_id,
            actor_user_id=3,
        )
    assert [row.race_id for row in RaceApplicability.list_for_precinct(1, 1)] == [
        race.race_id
    ]
    RaceApplicability.remove(**link, actor_user_id=3)
    assert RaceApplicability.list_for_precinct(1, 1) == []

    first_assignment = dict(election_id=1, precinct_id=1, manager_account_id=1)
    second_assignment = dict(election_id=1, precinct_id=2, manager_account_id=1)
    ManagerAssignment.assign(**first_assignment, actor_user_id=3)
    wrong_role = dict(election_id=1, precinct_id=1, manager_account_id=3)
    with pytest.raises(ValueError, match="Poll Manager"):
        ManagerAssignment.assign(**wrong_role, actor_user_id=3)
    with pytest.raises(ValueError, match="reassign"):
        ManagerAssignment.assign(**second_assignment, actor_user_id=3)
    assert [row.precinct_id for row in ManagerAssignment.list_for_election(1)] == [1]
    assert (
        ManagerAssignment.reassign(**second_assignment, actor_user_id=3).precinct_id
        == 2
    )
    with pytest.raises(ValueError, match="assignment"):
        ManagerAssignment.unassign(**first_assignment, actor_user_id=3)
    ManagerAssignment.unassign(**second_assignment, actor_user_id=3)
    assert ManagerAssignment.list_for_election(1) == []


def test_candidate_vote_count_increments_only_selected_candidate(
    ballot_parents: None,
) -> None:
    race = Race.create(election_id=1, name="Mayor", actor_user_id=3)
    first = Candidate.create(race_id=race.race_id, name="Taylor", actor_user_id=3)
    second = Candidate.create(race_id=race.race_id, name="Morgan", actor_user_id=3)

    assert first.vote_count == second.vote_count == 0
    assert Candidate.increment_vote_count(first.candidate_id).vote_count == 1
    assert Candidate.increment_vote_count(first.candidate_id).vote_count == 2
    counts = [row.vote_count for row in Candidate.list_for_race_id(race.race_id)]
    assert counts == [2, 0]
