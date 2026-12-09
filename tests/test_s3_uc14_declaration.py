"""UC14 precinct declarations, UC15 publication, and UC12 ballot auditing."""

from datetime import datetime
from http import HTTPStatus
from unittest import mock

import pytest
from sqlalchemy import text

from models.dbservice import DBService
from models.elections.ballot import Ballot
from models.precincts import ZipCoverage, assign_manager, parse_zip_range
from models.precincts import snapshot_started
from services.external.gmail import GmailService
from support.http import page_data
from support.s3 import UNDERWAY, Actor, World, add_election, audit_actions, get, post
from support.s3 import world

__all__ = ["world"]

ADA, GRACE, KIM, LEE = 1, 2, 3, 4
DECLARE = "/results/declare"


def _publish_ballot(precinct_id: int) -> None:
    DBService.execute(
        Ballot(
            election_id=1,
            precinct_id=precinct_id,
            activation_start=datetime.fromisoformat("2000-01-01 00:00:00"),
            activation_end=datetime.fromisoformat("2098-12-31 00:00:00"),
        )
    )


def _cast(actor: Actor, **choices: str) -> None:
    status, body = get("/vote/ballot?election_id=1", actor)
    assert status == HTTPStatus.OK, body
    hidden = {key: str(value) for key, value in page_data(body)["hidden"].items()}
    status, _, body = post("/vote/cast", actor, "/vote", **hidden, **choices)
    assert status == HTTPStatus.SEE_OTHER, body


def _close_polls() -> None:
    DBService.execute(
        text(
            "UPDATE election SET start_date = '2000-01-01 00:00:00', "
            "end_date = '2000-01-02 00:00:00' WHERE election_id = 1"
        )
    )


def _declare(actor: Actor, precinct_id: int, **fields: str) -> tuple[int, dict, str]:
    fields.setdefault("confirmed", "yes")
    return post(
        DECLARE,
        actor,
        DECLARE,
        election_id="1",
        precinct_id=str(precinct_id),
        **fields,
    )


def _status() -> str:
    return DBService.execute(
        text("SELECT election_status FROM election WHERE election_id = 1")
    ).scalar_one()


def _tallies() -> dict[tuple[int, int], int]:
    rows = DBService.execute(
        text("SELECT precinct_id, candidate_id, vote_count FROM precinct_tally")
    ).all()
    return {(precinct, candidate): count for precinct, candidate, count in rows}


@pytest.fixture
def polled(world: World) -> World:
    """North (Mayor + Council) and South (Mayor) with one vote each, polls open.

    The manager runs North and the other manager runs South, assigned the way
    an Administrator does it on the Precincts page.
    """
    admin = world.admin.user_id
    ZipCoverage.add(1, parse_zip_range("52242-0001", "0010"), actor_user_id=admin)
    ZipCoverage.add(2, parse_zip_range("52242-0050"), actor_user_id=admin)
    assign_manager(1, world.manager.user_id, actor_user_id=admin)
    assign_manager(2, world.other_manager.user_id, actor_user_id=admin)
    add_election(1, "City Election", UNDERWAY, [1, 2])
    with DBService.transaction() as db:
        for sql in (
            "INSERT INTO race (race_id, election_id, name, display_order) VALUES "
            "(1, 1, 'Mayor', 0), (2, 1, 'Council', 1)",
            "INSERT INTO candidate (candidate_id, race_id, name, display_order) VALUES "
            "(1, 1, 'Ada', 0), (2, 1, 'Grace', 1), (3, 2, 'Kim', 0), (4, 2, 'Lee', 1)",
            "INSERT INTO race_applicability VALUES (1, 1, 1), (1, 1, 2), (1, 2, 1)",
        ):
            db.exec(text(sql))
    _publish_ballot(1)
    _publish_ballot(2)
    snapshot_started()
    _cast(world.voter, race_1=str(ADA), race_2=str(KIM))
    _cast(world.neighbor, race_1=str(GRACE))
    return world


def test_votes_are_tallied_per_precinct(polled: World) -> None:
    assert _tallies() == {(1, ADA): 1, (1, KIM): 1, (2, GRACE): 1}
    totals = dict(
        DBService.execute(text("SELECT candidate_id, vote_count FROM candidate")).all()
    )
    assert totals == {ADA: 1, GRACE: 1, KIM: 1, LEE: 0}


def test_counts_stay_hidden_and_undeclarable_during_polling(polled: World) -> None:
    status, body = get(f"{DECLARE}?election_id=1&precinct_id=1", polled.manager)
    assert status == HTTPStatus.CONFLICT and "once polling closes" in body
    status, _, _ = _declare(polled.manager, 1)
    assert status == HTTPStatus.CONFLICT
    status, body = get(DECLARE, polled.manager)
    rows = page_data(body)["precincts"]
    assert [(row["precinct"], row["status"]) for row in rows] == [
        ("North", "Polling not closed")
    ]


def test_manager_reviews_and_declares_their_precinct(polled: World) -> None:
    _close_polls()
    status, body = get(DECLARE, polled.manager)
    assert status == HTTPStatus.OK
    assert [
        (row["precinct"], row["status"]) for row in page_data(body)["precincts"]
    ] == [("North", "Awaiting declaration")]

    status, body = get(f"{DECLARE}?election_id=1&precinct_id=1", polled.manager)
    data = page_data(body)
    assert status == HTTPStatus.OK
    assert data["detail"]["races"] == [
        {
            "name": "Mayor",
            "candidates": [{"name": "Ada", "votes": 1}, {"name": "Grace", "votes": 0}],
        },
        {
            "name": "Council",
            "candidates": [{"name": "Kim", "votes": 1}, {"name": "Lee", "votes": 0}],
        },
    ]
    assert data["form"]["precinct_id"] == 1

    with mock.patch.object(GmailService, "send_email") as sender:
        status, headers, _ = _declare(polled.manager, 1)
    assert status == HTTPStatus.SEE_OTHER
    assert headers["Location"].endswith("notice=declared")
    assert not sender.called  # South has not declared yet
    assert _status() != "Declared"
    assert "precinct_results_declared" in audit_actions(table="precinct")

    data = page_data(get(f"{DECLARE}?election_id=1&precinct_id=1", polled.manager)[1])
    assert data["detail"]["status"] == "Declared" and data["form"] is None
    results = page_data(get("/results", polled.voter)[1])
    assert results["elections"] == []


def test_manager_cannot_see_or_declare_another_precinct(polled: World) -> None:
    _close_polls()
    status, _ = get(f"{DECLARE}?election_id=1&precinct_id=2", polled.manager)
    assert status == HTTPStatus.FORBIDDEN
    status, _, _ = _declare(polled.manager, 2)
    assert status == HTTPStatus.FORBIDDEN
    assert not DBService.execute(text("SELECT * FROM precinct_declaration")).all()


def test_a_precinct_is_declared_only_once(polled: World) -> None:
    _close_polls()
    assert _declare(polled.manager, 1)[0] == HTTPStatus.SEE_OTHER
    status, _, body = _declare(polled.manager, 1)
    assert status == HTTPStatus.CONFLICT and "already been declared" in body


def test_declaring_requires_confirmation_and_a_valid_form(polled: World) -> None:
    _close_polls()
    assert _declare(polled.manager, 1, confirmed="")[0] == HTTPStatus.BAD_REQUEST
    assert _declare(polled.manager, 1, csrf_token="forged")[0] == HTTPStatus.FORBIDDEN
    assert not DBService.execute(text("SELECT * FROM precinct_declaration")).all()


def test_last_declaration_publishes_results_once(polled: World) -> None:
    _close_polls()
    with mock.patch.object(GmailService, "send_email") as sender:
        assert _declare(polled.manager, 1)[0] == HTTPStatus.SEE_OTHER
        status, headers, _ = _declare(polled.other_manager, 2)
    assert status == HTTPStatus.SEE_OTHER
    assert headers["Location"].endswith("notice=published")
    assert _status() == "Declared"
    assert sender.call_count == 2  # each eligible voter, once
    assert audit_actions(table="election").count("election_results_declared") == 1

    listing = page_data(get("/results", polled.voter)[1])
    assert [item["name"] for item in listing["elections"]] == ["City Election"]
    detail = page_data(get("/results?election_id=1", polled.voter)[1])
    assert detail["races"][0] == {
        "name": "Mayor",
        "candidates": [{"name": "Ada", "votes": 1}, {"name": "Grace", "votes": 1}],
    }


def test_administrator_can_declare_an_unmanaged_precinct(polled: World) -> None:
    _close_polls()
    DBService.execute(
        text("UPDATE account SET precinct_id = NULL WHERE user_id = :id").bindparams(
            id=polled.other_manager.user_id
        )
    )
    rows = page_data(get(DECLARE, polled.admin)[1])["precincts"]
    assert {row["precinct"] for row in rows} == {"North", "South"}
    assert _declare(polled.admin, 2)[0] == HTTPStatus.SEE_OTHER


def test_voters_cannot_declare(polled: World) -> None:
    _close_polls()
    assert get(DECLARE, polled.voter)[0] == HTTPStatus.FORBIDDEN
    assert _declare(polled.voter, 1)[0] == HTTPStatus.FORBIDDEN


def test_manager_ballot_activation_changes_are_audited(polled: World) -> None:
    fields = {"election_id": "1", "precinct_id": "1", "time_zone": "UTC"}
    status, _, body = post(
        "/ballots/activate",
        polled.manager,
        "/ballots/activate",
        **fields,
        action="deactivate",
    )
    assert status == HTTPStatus.OK, body
    status, _, body = post(
        "/ballots/activate",
        polled.manager,
        "/ballots/activate",
        **fields,
        action="activate",
        local_start="2000-01-01T00:00",
        local_end="2098-12-31T00:00",
    )
    assert status == HTTPStatus.OK, body
    assert audit_actions(table="ballot") == ["ballot_deactivated", "ballot_activated"]
    status, _, _ = post(
        "/ballots/activate",
        polled.manager,
        "/ballots/activate",
        election_id="1",
        precinct_id="2",
        time_zone="UTC",
        action="deactivate",
    )
    assert status == HTTPStatus.FORBIDDEN
    assert audit_actions(table="ballot") == ["ballot_deactivated", "ballot_activated"]


def test_race_results_are_released_once_by_administrators(polled: World) -> None:
    _close_polls()
    path = "/elections/races/release"
    status, _, _ = post(path, polled.manager, path, race_id="1")
    assert status == HTTPStatus.FORBIDDEN
    with mock.patch.object(GmailService, "send_email") as sender:
        assert post(path, polled.admin, path, race_id="1")[0] == HTTPStatus.OK
        status, _, body = post(path, polled.admin, path, race_id="1")
    assert status == HTTPStatus.CONFLICT and "already released" in body
    assert sender.call_count == 2
    assert audit_actions(table="race").count("race_results_released") == 1


def test_shared_message_pages_keep_the_signed_in_header(world: World) -> None:
    """Confirmation, error and 403 pages must not look like a logout.

    These pages are built without account details; the handler supplies the
    signed-in role so the page shows the account menu and navigation.
    """
    status, _, body = post(
        "/requests/decision", world.manager, "/requests/decision", decision="Maybe"
    )
    assert status == HTTPStatus.BAD_REQUEST
    assert page_data(body)["role"] == "Poll Manager"
    assert page_data(body)["account_name"]
    status, body = get("/precincts", world.manager)  # Administrator-only route
    assert status == HTTPStatus.FORBIDDEN
    assert page_data(body)["role"] == "Poll Manager"
    status, body = get("/precincts", None)  # signed out stays signed out
    assert status == HTTPStatus.UNAUTHORIZED
    assert "role" not in page_data(body)
