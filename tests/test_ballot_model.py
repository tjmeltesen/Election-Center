"""Smoke tests for PDF UC9 / UC12 / UC13 ballot APIs."""

import pytest

from models.elections.ballot import Ballot, getBallot, getRaces
from models.elections.race import Race, getCandidates
from support.uc03 import PAIR, election


def test_create_get_ballot_and_races(election):
    _admin, _manager, _voter = election
    ballot = Ballot.create(**PAIR)
    loaded = getBallot(**PAIR)
    assert loaded.ballot_id == ballot.ballot_id
    assert loaded.activation_start is None
    assert loaded.activation_end is None

    races = getRaces(loaded)
    assert [race.name for race in races] == ["Unlinked", "<script>", "Council"]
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
