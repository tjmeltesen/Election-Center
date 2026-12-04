"""UC03 storage contracts against the authoritative MySQL schema."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from models.dbservice import DBService
from support.database import reset_test_data
from support.uc03 import populate_source_parents


@pytest.fixture
def storage_database(test_schema: None) -> None:
    reset_test_data()


def test_race_inputs_require_positive_ids_and_nonempty_names() -> None:
    from models.elections.race import Race

    for invalid in (
        {"election_id": 0, "name": "Mayor"},
        {"election_id": 1, "name": " "},
        {"election_id": 1, "name": "A" * 256},
        {"election_id": 1, "name": "Mayor", "display_order": -1},
        {"election_id": 1, "name": "Mayor", "unexpected": "field"},
    ):
        with pytest.raises(ValueError):
            Race.create(actor_user_id=1, **invalid)


def test_sources_enforce_election_and_manager_scope(storage_database: None) -> None:
    from models.elections.manager_assignment import ManagerAssignment
    from models.elections.race import Race
    from models.elections.race_applicability import RaceApplicability

    with DBService.transaction() as session:
        connection = session.connection()
        populate_source_parents(connection)
        connection.execute(
            text(
                "INSERT INTO race (race_id, election_id, name, display_order) "
                "VALUES (1, 1, 'Z Race', 1), (2, 1, 'A Race', 0), "
                "(3, 1, 'B Race', 0)"
            )
        )
        connection.execute(
            text("INSERT INTO candidate (race_id, name) VALUES (1, 'A Candidate')")
        )
        connection.execute(text("INSERT INTO race_applicability VALUES (1, 1, 1)"))
        connection.execute(
            text(
                "INSERT INTO manager_assignment VALUES "
                "(1, 1, 1), (1, 1, 2), (2, 2, 1)"
            )
        )
        assert [
            row.race_id
            for row in session.exec(
                select(Race).order_by(Race.display_order, Race.race_id)
            )
        ] == [2, 3, 1]
        assert len(session.exec(select(ManagerAssignment)).all()) == 3
        assignment = session.get(ManagerAssignment, (1, 1))
        assert assignment is not None and assignment.participation.precinct_id == 1
        applicability = session.get(RaceApplicability, (1, 1, 1))
        assert (
            applicability is not None and applicability.participation.election_id == 1
        )
        race = applicability.race
        assert [candidate.name for candidate in race.candidates] == ["A Candidate"]
        assert race.candidates[0].race is race
        for statement in (
            "INSERT INTO race (election_id, name) VALUES (99, 'Missing election')",
            "INSERT INTO candidate (race_id, name) VALUES (99, 'Missing race')",
            "INSERT INTO race_applicability VALUES (2, 2, 1)",
            "INSERT INTO race_applicability VALUES (1, 1, 1)",
            "INSERT INTO manager_assignment VALUES (1, 2, 1)",
            "INSERT INTO manager_assignment VALUES (1, 2, 99)",
            "INSERT INTO manager_assignment VALUES (2, 1, 2)",
        ):
            with pytest.raises(IntegrityError):
                connection.execute(text(statement))
        session.rollback()
