from datetime import datetime
from http import HTTPStatus
from unittest import mock

import pytest
from services.external.gmail import GmailService
from sqlalchemy import text

from models.dbservice import DBService
from models.elections.ballot import Ballot
from models.elections.candidate import Candidate
from models.precincts import ZipCoverage, parse_zip_range, snapshot_started
from models.users.user import User
from support.http import page_data
from support.s3 import PAST, UNDERWAY, Actor, World, add_election, get, post, world

__all__ = ["world"]


def publish_ballot(
    precinct_id: int,
    *,
    opening: str = "2000-01-01 00:00:00",
    cutoff: str = "2098-12-31 00:00:00",
) -> None:
    """Store an activated ballot for the precinct."""
    DBService.execute(
        Ballot(
            election_id=1,
            precinct_id=precinct_id,
            activation_start=datetime.fromisoformat(opening),
            activation_end=datetime.fromisoformat(cutoff),
        )
    )


@pytest.fixture
def release_ballot(world: World) -> World:
    """Voter in North (Mayor + Council), neighbour in South (Mayor only)."""
    admin = world.admin.user_id
    ZipCoverage.add(1, parse_zip_range("52242-0001", "0010"), actor_user_id=admin)
    ZipCoverage.add(2, parse_zip_range("52242-0050"), actor_user_id=admin)
    add_election(1, "City Election", PAST, [1, 2])
    with DBService.transaction() as db:
        for sql in (
            "INSERT INTO race (race_id, election_id, name, display_order) VALUES "
            "(1, 1, 'Mayor', 0), (2, 1, 'Council', 1)",
            "INSERT INTO candidate (candidate_id, race_id, name, display_order) VALUES "
            "(1, 1, 'Ada', 0), (2, 1, 'Grace', 1), (3, 2, 'Kim', 0), (4, 2, 'Lee', 1)",
            "INSERT INTO race_applicability VALUES (1, 1, 1), (1, 1, 2), (1, 2, 1)",
        ):
            db.exec(text(sql))
    publish_ballot(1)
    publish_ballot(2)
    snapshot_started()
    return world


def release_form(actor: Actor) -> dict[str, str]:
    status, body = get("/elections/races/release?race_id=1", actor)
    assert status == HTTPStatus.OK, body
    fields = page_data(body)
    return {"csrf_token": fields["csrf_token"], "race_id": str(fields["record_id"])}


@pytest.mark.parametrize("missing_voter", [False, True])
def test_release_ballot_sends(release_ballot: World, missing_voter: bool) -> None:
    """Release to voters whose contact records are still available."""
    fields = release_form(release_ballot.admin)
    get_user = User.get_by_id

    def lookup(user_id: int) -> User | None:
        if missing_voter and user_id == release_ballot.voter.user_id:
            return None
        return get_user(user_id)

    with (
        mock.patch.object(User, "get_by_id", side_effect=lookup),
        mock.patch.object(GmailService, "send_email") as sender,
    ):
        status, _, _ = post(
            "/elections/races/release", release_ballot.admin, "/elections", **fields
        )
        assert status == HTTPStatus.OK
        assert sender.call_count == (1 if missing_voter else 2)


def test_cannot_email_results_during_polling(world: World) -> None:
    add_election(1, "Active election", UNDERWAY, [1])
    DBService.execute(
        text("INSERT INTO race (race_id, election_id, name) VALUES (1, 1, 'Council')")
    )
    path = "/elections/races/release"
    with mock.patch.object(GmailService, "send_email") as sender:
        status, _, _ = post(path, world.admin, path, race_id="1")
        assert status == HTTPStatus.CONFLICT
        sender.assert_not_called()


@pytest.mark.parametrize(
    ("race_id", "expected"),
    [("invalid", HTTPStatus.BAD_REQUEST), ("999999", HTTPStatus.NOT_FOUND)],
)
def test_release_rejects_invalid_or_missing_race(
    world: World, race_id: str, expected: HTTPStatus
) -> None:
    """Reject an unusable race ID before sending any results."""
    path = "/elections/races/release"
    with mock.patch.object(GmailService, "send_email") as sender:
        status, _, _ = post(path, world.admin, path, race_id=race_id)
        assert status == expected
        sender.assert_not_called()
