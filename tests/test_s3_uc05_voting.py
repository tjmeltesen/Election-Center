"""S3 UC05: cast a vote, against MySQL."""

from datetime import datetime
from http import HTTPStatus
import re

import pytest
from sqlalchemy import text

from models.dbservice import DBService
from models.elections.ballot import Ballot
from models.elections.candidate import Candidate
from models.precincts import ZipCoverage, parse_zip_range, snapshot_started
from support.s3 import FUTURE, PAST, UNDERWAY, World, add_election, get, post, world

__all__ = ["world"]

MAYOR, COUNCIL = 1, 2
ADA, GRACE, KIM, LEE = 1, 2, 3, 4


def counts() -> dict[int, int]:
    return dict(
        DBService.execute(text("SELECT candidate_id, vote_count FROM candidate")).all()
    )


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
def ballot(world: World) -> World:
    """Voter in North (Mayor + Council), neighbour in South (Mayor only)."""
    admin = world.admin.user_id
    ZipCoverage.add(1, parse_zip_range("52242-0001", "0010"), actor_user_id=admin)
    ZipCoverage.add(2, parse_zip_range("52242-0050"), actor_user_id=admin)
    add_election(1, "City Election", UNDERWAY, [1, 2])
    with DBService.transaction() as db:
        for sql in (
            "INSERT INTO race (race_id, election_id, name, display_order) VALUES "
            "(1, 1, 'Mayor', 0), (2, 1, 'Council', 1)",
            "INSERT INTO candidate (candidate_id, race_id, name, display_order) VALUES "
            "(1, 1, 'Ada', 0), (2, 1, 'Grace', 1), (3, 2, 'Kim', 0), (4, 2, 'Lee', 1)",
            "UPDATE candidate SET party_affiliation = 'Independent', "
            "biography = 'Local teacher', platform_summary = 'Expand library hours' "
            "WHERE candidate_id = 1",
            "INSERT INTO race_applicability VALUES (1, 1, 1), (1, 1, 2), (1, 2, 1)",
        ):
            db.exec(text(sql))
    publish_ballot(1)
    publish_ballot(2)
    snapshot_started()
    return world


def ballot_form(world: World, actor: object = None) -> dict[str, str]:
    """Open the ballot page and return its hidden fields."""
    status, body = get("/vote/ballot?election_id=1", actor or world.voter)  # type: ignore[arg-type]
    assert status == HTTPStatus.OK, body
    from support.http import page_data

    return {key: str(value) for key, value in page_data(body)["hidden"].items()}


def cast(
    world: World, actor: object = None, **choices: str
) -> tuple[int, dict[str, str], str]:
    fields = ballot_form(world, actor)
    return post("/vote/cast", actor or world.voter, "/vote", **fields, **choices)  # type: ignore[arg-type]


def test_voter_sees_every_race_and_candidate_on_their_ballot(ballot: World) -> None:
    status, body = get("/vote", ballot.voter)
    assert status == HTTPStatus.OK
    assert "City Election" in body and "North" in body and '"state": "Open"' in body
    status, body = get("/vote/ballot?election_id=1", ballot.voter)
    for name in ("Mayor", "Council", "Ada", "Grace", "Kim", "Lee"):
        assert name in body
    from support.http import page_data

    data = page_data(body)
    races = data["snapshot"]["races"]
    assert len(races) == 2
    assert races[0]["candidates"][0] == {
        "candidate_id": ADA,
        "name": "Ada",
        "party_affiliation": "Independent",
        "biography": "Local teacher",
        "platform_summary": "Expand library hours",
    }
    assert data["abstain"] == "abstain"
    status, body = get("/vote/ballot?election_id=1", ballot.neighbor)
    assert "Mayor" in body and "Council" not in body


def test_voter_overview_lists_elections_independently_of_ballots(ballot: World) -> None:
    from support.http import page_data

    add_election(2, "South Ward Election", UNDERWAY, [2])
    add_election(3, "Future Election", FUTURE, [1])
    add_election(4, "Past Election", PAST, [1])

    status, body = get("/home", ballot.voter)
    assert status == HTTPStatus.OK
    assert "Elections in progress" in body and "Upcoming elections" in body

    status, body = get("/vote?overview=1", ballot.voter)
    assert status == HTTPStatus.OK
    data = page_data(body)
    assert [item["name"] for item in data["schedule"]["in_progress"]] == [
        "City Election",
        "South Ward Election",
    ]
    assert [item["name"] for item in data["schedule"]["upcoming"]] == [
        "Future Election"
    ]
    assert [
        (item["name"], item["state"])
        for item in data["elections"]
        if item["state"] != "Closed"
    ] == [("City Election", "Open")]

    status, body = get("/vote", ballot.voter)
    assert status == HTTPStatus.OK
    assert "schedule" not in page_data(body)


def test_review_then_cast_counts_selections_and_marks_voter(ballot: World) -> None:
    from support.http import page_data

    fields = ballot_form(ballot)
    status, _, review = post(
        "/vote/review", ballot.voter, "/vote", **fields, race_1="1", race_2="abstain"
    )
    assert status == HTTPStatus.OK
    assert 'formaction="/vote/review"' in review
    review_data = page_data(review)
    assert review_data["choices"] == [
        {"race": "Mayor", "choice": "Ada", "party_affiliation": "Independent"},
        {"race": "Council", "choice": "Left blank", "party_affiliation": None},
    ]

    status, headers, editor = post(
        "/vote/review",
        ballot.voter,
        "/vote",
        **review_data["hidden"],
        **review_data["selections"],
        change_choices="1",
    )
    assert status == HTTPStatus.OK
    assert headers["Cache-Control"] == "no-store"
    editor_data = page_data(editor)
    assert editor_data["selections"] == {"race_1": ADA, "race_2": "abstain"}

    selections = {**editor_data["selections"], "race_1": GRACE}
    status, _, review = post(
        "/vote/review", ballot.voter, "/vote", **editor_data["hidden"], **selections
    )
    assert status == HTTPStatus.OK
    assert page_data(review)["choices"] == [
        {"race": "Mayor", "choice": "Grace", "party_affiliation": None},
        {"race": "Council", "choice": "Left blank", "party_affiliation": None},
    ]
    assert counts() == {ADA: 0, GRACE: 0, KIM: 0, LEE: 0}  # review casts nothing
    status, headers, body = post(
        "/vote/cast", ballot.voter, "/vote", **page_data(review)["hidden"], **selections
    )
    assert status == HTTPStatus.SEE_OTHER
    assert headers["Location"] == "/vote/done" and body == ""
    assert counts() == {ADA: 0, GRACE: 1, KIM: 0, LEE: 0}
    done = get("/vote/done", ballot.voter)[1]
    assert "Vote recorded" in done
    assert "Grace" not in done and "Mayor" not in done  # UC05-FR02
    assert "Voted" in get("/vote", ballot.voter)[1]


def test_voter_can_vote_only_once(ballot: World) -> None:
    fields = ballot_form(ballot)
    post("/vote/cast", ballot.voter, "/vote", **fields, race_1="1", race_2="3")
    status, body = get("/vote/ballot?election_id=1", ballot.voter)
    assert status == HTTPStatus.CONFLICT and "already voted" in body
    status, _, body = post(
        "/vote/cast", ballot.voter, "/vote", **fields, race_1="2", race_2="4"
    )
    assert status == HTTPStatus.CONFLICT and "already voted" in body
    assert counts() == {ADA: 1, GRACE: 0, KIM: 1, LEE: 0}


@pytest.mark.parametrize(
    "choices",
    [
        {"race_1": ["1", "2"], "race_2": "3"},  # two candidates in one race
        {"race_1": "3", "race_2": "3"},  # candidate from another race
        {"race_1": "1"},  # race left unanswered
        {"race_1": "1", "race_2": "3", "race_9": "1"},  # race not on ballot
        {"race_1": "x", "race_2": "3"},
    ],
)
def test_invalid_ballots_change_no_counts(ballot: World, choices: dict) -> None:
    fields = ballot_form(ballot)
    for path in ("/vote/review", "/vote/cast"):
        status, _, _ = post(path, ballot.voter, "/vote", **fields, **choices)
        assert status == HTTPStatus.BAD_REQUEST
    assert set(counts().values()) == {0}
    assert ballot_form(ballot)  # still allowed to vote


def test_voter_cannot_vote_in_races_outside_their_precinct(ballot: World) -> None:
    status, _, _ = cast(ballot, ballot.neighbor, race_1="1", race_2="3")
    assert status == HTTPStatus.BAD_REQUEST
    status, _, _ = cast(ballot, ballot.neighbor, race_1="1")
    assert status == HTTPStatus.SEE_OTHER
    assert counts() == {ADA: 1, GRACE: 0, KIM: 0, LEE: 0}


def test_ballot_without_precinct_races_cannot_be_cast(ballot: World) -> None:
    fields = ballot_form(ballot)
    DBService.execute(text("DELETE FROM race_applicability WHERE precinct_id = 1"))

    assert get("/vote/ballot?election_id=1", ballot.voter)[0] == HTTPStatus.CONFLICT
    status, _, _ = post("/vote/cast", ballot.voter, "/vote", **fields)
    assert status == HTTPStatus.CONFLICT
    assert set(counts().values()) == {0}


def test_nothing_links_a_voter_to_a_selection(ballot: World) -> None:
    cast(ballot, race_1="2", race_2="4")
    columns = (
        DBService.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = DATABASE() AND table_name = 'election_participation'"
            )
        )
        .scalars()
        .all()
    )
    assert sorted(c.lower() for c in columns) == ["election_id", "user_id"]
    audits = DBService.execute(
        text(
            "SELECT action, table_name, row_id, affected_user_id, "
            "redacted_change_summary FROM audit_event WHERE action = 'vote_cast'"
        )
    ).all()
    assert [tuple(row) for row in audits] == [
        ("vote_cast", "election", 1, ballot.voter.user_id, "ballot cast")
    ]
    # UC05-FR03: no audit entry for the vote-count increments.
    assert (
        DBService.execute(
            text("SELECT COUNT(*) FROM audit_event WHERE table_name = 'candidate'")
        ).scalar_one()
        == 0
    )


def test_closed_or_missing_ballot_rejects_votes(ballot: World) -> None:
    fields = ballot_form(ballot)
    with DBService.transaction() as db:
        db.exec(
            text(
                "UPDATE ballot SET activation_start = '2000-01-01', "
                "activation_end = '2000-01-02' WHERE precinct_id = 1"
            )
        )
    assert get("/vote/ballot?election_id=1", ballot.voter)[0] == HTTPStatus.CONFLICT
    status, _, body = post(
        "/vote/cast", ballot.voter, "/vote", **fields, race_1="1", race_2="3"
    )
    assert status == HTTPStatus.CONFLICT and "not open for voting" in body
    assert set(counts().values()) == {0}
    assert (
        "Not open" in get("/vote", ballot.voter)[1]
        or "Closed" in get("/vote", ballot.voter)[1]
    )


def test_voters_outside_the_eligibility_snapshot_cannot_vote(ballot: World) -> None:
    # Unassigned when the election started, so never eligible for it.
    with DBService.transaction() as db:
        db.exec(
            text("DELETE FROM election_eligibility WHERE user_id = :id").bindparams(
                id=ballot.neighbor.user_id
            )
        )
    status, body = get("/vote/ballot?election_id=1", ballot.neighbor)
    assert status == HTTPStatus.NOT_FOUND and "not eligible" in body
    assert "No elections at this time" in get("/vote", ballot.neighbor)[1]


@pytest.mark.parametrize("who", ["admin", "manager"])
def test_only_voters_can_vote(ballot: World, who: str) -> None:
    actor = getattr(ballot, who)
    assert get("/vote", actor)[0] == HTTPStatus.FORBIDDEN
    assert get("/vote/ballot?election_id=1", actor)[0] == HTTPStatus.FORBIDDEN
    status, _, _ = post(
        "/vote/cast",
        actor,
        "/vote",
        election_id="1",
        race_1="1",
        race_2="3",
    )
    assert status == HTTPStatus.FORBIDDEN
    assert get("/vote", None)[0] == HTTPStatus.UNAUTHORIZED


def test_forged_cast_is_rejected(ballot: World) -> None:
    fields = ballot_form(ballot)
    fields["csrf_token"] = "forged"
    status, _, _ = post(
        "/vote/cast", ballot.voter, "/vote", **fields, race_1="1", race_2="3"
    )
    assert status == HTTPStatus.FORBIDDEN
    assert set(counts().values()) == {0}


def test_vote_counts_cannot_be_set_through_candidate_api(ballot: World) -> None:
    with pytest.raises(ValueError, match="vote_count"):
        Candidate.create(
            actor_user_id=ballot.admin.user_id,
            race_id=1,
            name="Stuffed",
            vote_count=500,
        )
    with pytest.raises(ValueError, match="vote_count"):
        Candidate.update(1, actor_user_id=ballot.admin.user_id, vote_count=500)
