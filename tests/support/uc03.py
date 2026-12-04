"""Test data and request helpers for the precinct ballot workflow."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
import json
from typing import Any, NamedTuple

import pytest
from sqlalchemy import Connection, text

from models.dbservice import DBService
from models.elections.ballot import BallotApproval
from services.internal import ballotService as ballots
from services.security.ballot_tokens import preview_proof
from support.database import reset_test_data
from support.http import simulate_request
from support.records import account

BEFORE = "2030-01-06T12:00"
OPENING = "2030-01-07T09:00"
CUTOFF = "2030-01-09T17:00"
END = "2030-01-14T20:00"
PAIR = {"election_id": 1, "precinct_id": 1}
QUERY = "?election_id=1&precinct_id=1"

SETUP = "/ballots/setup"
SETUP_DATA = SETUP + "/data" + QUERY
PREVIEW = "/ballots/preview"
PREVIEW_DATA = PREVIEW + "/data" + QUERY
APPROVE_DATA = "/ballots/approve/data" + QUERY
ACTIVATE = "/ballots/activate"
GENERATE = "/ballots/generate"
LIST = "/ballots/data"
STATUS = LIST + QUERY
CREATE_DATA = "/ballots/new/data"


class Actor(NamedTuple):
    user_id: int
    token: str

    @property
    def cookie(self) -> str:
        """Return this actor's authenticated HTTP cookie."""
        return f"session_token={self.token}"


def populate_geography(connection: Connection) -> None:
    """Seed the two precincts shared by the ballot and source fixtures."""
    for statement in (
        "INSERT INTO state VALUES (1, 'IA', 'Iowa')",
        "INSERT INTO county VALUES (1, 1, 'County')",
        "INSERT INTO city VALUES (1, 1, 'City')",
        "INSERT INTO precinct VALUES (1, 1, NULL, 'North'), (2, 1, NULL, 'South')",
    ):
        connection.execute(text(statement))


def populate_source_parents(connection: Connection) -> None:
    """Seed the elections and accounts shared by the source API tests."""
    populate_geography(connection)
    for statement in (
        "INSERT INTO account (user_id, role_id, account_status) "
        "SELECT 1, role_id, 'Approved' FROM role WHERE role_name = 'Poll Manager'",
        "INSERT INTO account (user_id, role_id, account_status) "
        "SELECT 2, role_id, 'Approved' FROM role WHERE role_name = 'Poll Manager'",
        "INSERT INTO election (election_id, name, start_date, end_date) VALUES "
        "(1, 'Primary', '2099-06-01', '2099-06-06'), "
        "(2, 'General', '2099-11-01', '2099-11-06')",
        "INSERT INTO election_precinct VALUES (1, 1), (1, 2), (2, 2)",
    ):
        connection.execute(text(statement))


@pytest.fixture
def election(test_schema: None) -> tuple[Actor, Actor, Actor]:
    """Seed one election, two precincts, and actors with distinct permissions."""
    reset_test_data()
    with DBService.transaction() as db:
        admin, manager, voter = [
            Actor(
                account(
                    db,
                    name=role,
                    email=f"{token}@example.test",
                    password_hash="fixture",
                    role=role,
                    token=token,
                ).user_id,
                token,
            )
            for role, token in (
                ("Administrator", "admin"),
                ("Poll Manager", "manager"),
                ("Voter", "voter"),
            )
        ]
        populate_geography(db.connection())
        for sql in (
            "INSERT INTO election (election_id, name, start_date, end_date) "
            f"VALUES (1, 'Primary', '{OPENING}', '{END}')",
            "INSERT INTO election_precinct VALUES (1, 1), (1, 2)",
            f"INSERT INTO manager_assignment VALUES (1, 1, {manager.user_id})",
            "INSERT INTO race (race_id, election_id, name, display_order) VALUES "
            "(1, 1, 'Council', 2), (2, 1, '<script>', 1), (3, 1, 'Unlinked', 0)",
            "INSERT INTO candidate (candidate_id, race_id, name, display_order) VALUES "
            "(1, 2, 'A', 1), (2, 2, 'B', 1), (3, 1, 'C', 1), (4, 3, 'Excluded', 0)",
            "INSERT INTO race_applicability VALUES (1, 1, 1), (1, 1, 2)",
        ):
            db.exec(text(sql))
    return admin, manager, voter


@contextmanager
def at_time(value: str) -> Iterator[None]:
    """Set the MySQL clock for a disposable test transaction."""
    with DBService.transaction() as db:
        connection = db.connection()
        seconds = datetime.fromisoformat(value).replace(tzinfo=UTC).timestamp()
        connection.execute(text("SET timestamp = :seconds"), {"seconds": seconds})
        try:
            yield
        finally:
            connection.execute(text("SET timestamp = DEFAULT"))


def request(
    path: str,
    cookie: str | None = None,
    *,
    fields: dict[str, Any] | None = None,
    status: int = 200,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Validate and decode a ballot API response."""
    method = "GET" if fields is None else "POST"
    code, headers, body = simulate_request(method, path, fields, cookie)
    assert code == status, (path, body)
    headers = dict(headers)
    assert headers["Content-Type"].startswith("application/json")
    assert headers["Cache-Control"] == "no-store"
    return json.loads(body), headers


def draft(admin: Actor) -> ballots.BallotView:
    """Generate the North precinct draft."""
    return ballots.generate_ballot(admin.user_id, **PAIR)


def reviewed(
    view: ballots.BallotView,
    actor: Actor,
    *,
    opening: str = OPENING,
    cutoff: str = CUTOFF,
) -> BallotApproval:
    """Prepare a signed approval for the current ballot revision."""
    assert view.ballot is not None and view.snapshot is not None
    revision = view.ballot.revision
    proof = preview_proof(
        actor.token,
        ballot_id=view.ballot.ballot_id,
        revision=revision,
        digest=ballots.snapshot_digest(view.snapshot),
    )
    return BallotApproval.model_validate(
        dict(
            expected_revision=revision,
            proof=proof,
            confirmed=True,
            local_start=opening,
            local_end=cutoff,
        )
    )


def approve(actor: Actor, form: BallotApproval) -> ballots.BallotView:
    """Submit an approval using the actor's session."""
    return ballots.approve_ballot(
        actor.user_id, submitted=form, session_token=actor.token, **PAIR
    )


def http_review(actor: Actor) -> tuple[dict[str, Any], dict[str, Any]]:
    """Carry a signed preview cookie to the ballot approval endpoint."""
    payload, headers = request(PREVIEW_DATA, actor.cookie)
    cookie = headers["Set-Cookie"]
    assert "HttpOnly; Path=/ballots/approve; SameSite=Strict" in cookie
    review_cookie = f"{actor.cookie}; {cookie.split(';', 1)[0]}"
    form = request(APPROVE_DATA, review_cookie)[0]["form"]
    return payload["snapshot"], dict(
        **PAIR,
        confirmed="yes",
        local_start=OPENING,
        local_end=CUTOFF,
        expected_revision=form["revision"],
        proof=form["proof"],
        csrf_token=form["csrf"],
    )
