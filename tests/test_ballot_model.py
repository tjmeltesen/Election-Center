"""Smoke tests for PDF UC9 / UC12 / UC13 ballot APIs."""

import pytest
from sqlmodel import delete

from db.initdb import upgrade_schema
from models.dbservice import DBService
from models.elections import guards
from models.elections.ballot import Ballot, getBallot, getRaces
from models.elections.manager_assignment import ManagerAssignment
from models.elections.race import Race, getCandidates
from models.geographic import Constituency, Precinct
from models.precincts.links import assign_manager, unassign_manager
from support.uc03 import PAIR, election


def test_create_get_ballot_and_races(election):
    _admin, _manager, _voter = election
    ballot = Ballot.create(**PAIR)
    loaded = getBallot(**PAIR)
    assert loaded.ballot_id == ballot.ballot_id
    assert loaded.activation_start is None
    assert loaded.activation_end is None

    races = getRaces(loaded)
    assert [race.name for race in races] == ["<script>", "Council"]
    assert all(isinstance(race, Race) for race in races)

    council = next(race for race in races if race.name == "Council")
    assert [c.name for c in getCandidates(council)] == ["C"]

    with pytest.raises(ValueError, match="already exists"):
        Ballot.create(**PAIR)


def test_activate_and_deactivate(election):
    _admin, _manager, _voter = election
    ballot = Ballot.create(**PAIR)
    ballot.activate("2030-01-07 09:00:00", "2030-01-09 17:00:00")
    loaded = getBallot(**PAIR)
    assert loaded.activation_start is not None
    assert loaded.activation_end is not None

    loaded.deactivate()
    cleared = getBallot(**PAIR)
    assert cleared.activation_start is None
    assert cleared.activation_end is None

    with pytest.raises(ValueError, match="Activation"):
        Ballot.create(
            **PAIR,
            activation_start="2030-01-07 09:00:00",
            activation_end="2030-01-09 17:00:00",
        )


def test_constituency_assignment_does_not_replace_explicit_ballot_races(election):
    admin, _manager, _voter = election
    constituency = Constituency.create(
        actor_user_id=admin.user_id, city_id=1, constituency_name="District"
    )
    precinct = Precinct.get_by_id(PAIR["precinct_id"])
    assert precinct is not None
    ballot = Ballot.create(**PAIR)
    before = [race.race_id for race in getRaces(ballot)]
    precinct.update(
        actor_user_id=admin.user_id, constituency_id=constituency.constituency_id
    )
    assert [race.race_id for race in getRaces(ballot)] == before


def test_geography_manager_assignment_authorizes_ballots_and_tracks_moves(election):
    admin, manager, _voter = election
    DBService.execute(delete(ManagerAssignment))
    assign_manager(1, manager.user_id, actor_user_id=admin.user_id)
    guards.require_authorized_pair(manager.user_id, **PAIR)
    assert [
        precinct.precinct_id
        for _, precinct in guards.participating_pairs(manager_id=manager.user_id)
    ] == [1]

    assign_manager(2, manager.user_id, actor_user_id=admin.user_id)
    with pytest.raises(guards.BallotAccessError):
        guards.require_authorized_pair(manager.user_id, **PAIR)
    assert [
        precinct.precinct_id
        for _, precinct in guards.participating_pairs(manager_id=manager.user_id)
    ] == [2]
    unassign_manager(2, manager.user_id, actor_user_id=admin.user_id)
    assert guards.participating_pairs(manager_id=manager.user_id) == []


def test_explicit_election_manager_assignment_overrides_default_precinct(election):
    admin, manager, _voter = election
    assign_manager(2, manager.user_id, actor_user_id=admin.user_id)
    guards.require_authorized_pair(manager.user_id, **PAIR)
    with pytest.raises(guards.BallotAccessError):
        guards.require_authorized_pair(manager.user_id, election_id=1, precinct_id=2)
    assert [
        precinct.precinct_id
        for _, precinct in guards.participating_pairs(manager_id=manager.user_id)
    ] == [1]


def test_upgrade_preserves_legacy_snapshots_and_allows_new_ballots(election):
    old = Ballot.create(**PAIR)
    with (
        DBService.engine()
        .connect()
        .execution_options(isolation_level="AUTOCOMMIT") as connection
    ):
        connection.exec_driver_sql("ALTER TABLE ballot ADD COLUMN snapshot JSON NULL")
        try:
            connection.exec_driver_sql(
                """UPDATE ballot SET snapshot = '{"historical": true}'"""
            )
            connection.exec_driver_sql(
                "ALTER TABLE ballot MODIFY COLUMN snapshot JSON NOT NULL"
            )
            upgrade_schema(connection)
            upgrade_schema(connection)
            assert (
                connection.exec_driver_sql(
                    "SELECT JSON_EXTRACT(snapshot, '$.historical') "
                    "FROM ballot WHERE ballot_id = %s",
                    (old.ballot_id,),
                ).scalar_one()
                == "true"
            )
            assert (
                Ballot.create(election_id=1, precinct_id=2).ballot_id != old.ballot_id
            )
        finally:
            connection.exec_driver_sql("ALTER TABLE ballot DROP COLUMN snapshot")
