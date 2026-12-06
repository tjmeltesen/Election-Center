"""Test data and request helpers for the precinct ballot workflow."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
import json
from typing import Any, NamedTuple

import pytest
from sqlalchemy import Connection, text

from models.dbservice import DBService
from models.elections import guards
from models.elections.ballot import Ballot, getBallot
from support.database import reset_test_data
from support.http import simulate_request
from support.records import account

BEFORE = "2030-01-06T12:00"
OPENING = "2030-01-07T09:00"
CUTOFF = "2030-01-09T17:00"
END = "2030-01-14T20:00"
PAIR = {"election_id": 1, "precinct_id": 1}
QUERY = "?election_id=1&precinct_id=1"

PREVIEW = "/ballots/preview"
PREVIEW_DATA = PREVIEW + "/data" + QUERY
GENERATE = "/ballots/generate"
LIST = "/ballots/data"
STATUS = LIST + QUERY
CREATE_DATA = "/ballots/new/data"


class Actor(NamedTuple):
    user_id: int
    token: str

    @property
    def cookie(self) -> str:
        return f"session_token={self.token}"


def populate_geography(connection: Connection) -> None:
    for statement in (
        "INSERT INTO state VALUES (1, 'IA', 'Iowa')",
        "INSERT INTO county VALUES (1, 1, 'County')",
        "INSERT INTO city VALUES (1, 1, 'City')",
        "INSERT INTO precinct VALUES (1, 1, NULL, 'North'), (2, 1, NULL, 'South')",
    ):
        connection.execute(text(statement))


@pytest.fixture
def election(test_schema: None) -> tuple[Actor, Actor, Actor]:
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
    method = "GET" if fields is None else "POST"
    code, headers, body = simulate_request(method, path, fields, cookie)
    assert code == status, (path, body)
    headers = dict(headers)
    assert headers["Content-Type"].startswith("application/json")
    assert headers["Cache-Control"] == "no-store"
    return json.loads(body), headers


def draft(admin: Actor) -> Ballot:
    """UC9 create after confirm."""
    with DBService.transaction():
        guards.require_authorized_pair(
            admin.user_id, **PAIR, required_role="Administrator"
        )
        try:
            return getBallot(**PAIR)
        except ValueError:
            return Ballot.create(**PAIR)
