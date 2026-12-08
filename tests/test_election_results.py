from http import HTTPStatus

from sqlalchemy import text

from models.dbservice import DBService
from models.elections import Election
from support.http import page_data, simulate_request
from support.s3 import FUTURE, PAST, UNDERWAY, World, add_election, world

__all__ = ["world"]


def test_results_show_aggregates_only_after_polls_close_and_release(
    world: World,
) -> None:
    add_election(1, "Ended election", PAST, [1, 2])
    add_election(2, "Active election", UNDERWAY, [1])
    add_election(3, "Future election", FUTURE, [1])
    with DBService.transaction() as db:
        db.exec(
            text(
                "INSERT INTO race (race_id, election_id, name) VALUES "
                "(1, 1, 'Council'), (2, 2, 'Ongoing race')"
            )
        )
        db.exec(
            text(
                "INSERT INTO candidate (race_id, name, vote_count) VALUES "
                "(1, 'Robin', 12), (1, 'Sam', 4), (2, 'Active candidate', 99)"
            )
        )

    def results(path: str, cookie: str | None) -> tuple[int, bytes]:
        status, _, body = simulate_request(
            "GET", path, cookie=cookie, accept="application/json"
        )
        return status, body

    assert results("/results", None)[0] == HTTPStatus.UNAUTHORIZED
    Election.refresh_statuses()
    assert page_data(results("/results", world.voter.cookie)[1])["elections"] == []
    assert (
        results("/results?election_id=1", world.voter.cookie)[0] == HTTPStatus.NOT_FOUND
    )
    assert not Election.declare_results(2)
    assert not Election.declare_results(3)
    assert Election.declare_results(1)
    assert not Election.declare_results(1)
    Election.refresh_statuses()
    DBService.execute(
        text("UPDATE election SET election_status = 'Declared' WHERE election_id = 2")
    )
    for actor in (world.voter, world.admin, world.manager):
        status, body = results("/results", actor.cookie)
        assert status == HTTPStatus.OK
        assert [row["election_id"] for row in page_data(body)["elections"]] == [1]

        status, body = results("/results?election_id=1", actor.cookie)
        assert status == HTTPStatus.OK
        assert page_data(body)["races"] == [
            {
                "name": "Council",
                "candidates": [
                    {"name": "Robin", "votes": 12},
                    {"name": "Sam", "votes": 4},
                ],
            }
        ]

        for election_id in (2, 3):
            status, body = results(f"/results?election_id={election_id}", actor.cookie)
            assert status == HTTPStatus.NOT_FOUND
            assert "races" not in page_data(body)
