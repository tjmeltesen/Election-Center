"""Shared fixtures for Sprint 3 UC01 (precincts) and UC04 (results) tests."""

from typing import Any, NamedTuple

import pytest
from sqlalchemy import text

from models.dbservice import DBService
from models.users.user import User
from services.security.hashing import generate_csrf_token
from support.database import reset_test_data
from support.http import simulate_request
from support.records import account

PASSWORD = "correct-horse"
PAST = ("2000-01-01 00:00:00", "2000-01-02 00:00:00")
UNDERWAY = ("2000-01-01 00:00:00", "2099-01-01 00:00:00")
FUTURE = ("2099-01-01 00:00:00", "2099-01-02 00:00:00")
PROFILE = {
    "polling_location": "100 Main St, Iowa City",
    "office_name": "Johnson County Auditor",
    "office_phone": "(319) 555-0100",
    "office_email": "Elections@Example.test",
    "office_mailing_address": "PO Box 1, Iowa City IA 52244",
}


class Actor(NamedTuple):
    user_id: int
    token: str

    @property
    def cookie(self) -> str:
        return f"session_token={self.token}"


class World(NamedTuple):
    admin: Actor
    manager: Actor
    other_manager: Actor
    voter: Actor
    neighbor: Actor


def _actor(db: Any, role: str, token: str, **address: Any) -> Actor:
    record = account(
        db,
        name=f"{role} {token}",
        email=f"{token}@example.test",
        password_hash=User.hash_for_storage(PASSWORD),
        role=role,
        token=token,
        **address,
    )
    assert record.user_id is not None
    return Actor(record.user_id, token)


@pytest.fixture
def world(test_schema: None) -> World:
    """Two precincts in one city, two constituencies, staff and two Voters.

    The Voters live in ZIP 52242 at add-on codes 0005 and 0050; no precinct
    covers anything yet.
    """
    reset_test_data()
    with DBService.transaction() as db:
        for statement in (
            "INSERT INTO state VALUES (1, 'IA', 'Iowa')",
            "INSERT INTO county VALUES (1, 1, 'Johnson')",
            "INSERT INTO city VALUES (1, 1, 'Iowa City')",
            "INSERT INTO electoral_constituency VALUES "
            "(1, 1, 'Congressional District 1'), (2, 1, 'Ward 3')",
            "INSERT INTO precinct VALUES (1, 1, NULL, 'North'), (2, 1, NULL, 'South')",
        ):
            db.exec(text(statement))
        admin = _actor(db, "Administrator", "admin")
        manager = _actor(db, "Poll Manager", "manager")
        other = _actor(db, "Poll Manager", "other-manager")
        voter = _actor(db, "Voter", "voter", street="1 Elm St", zip_code="52242")
        neighbor = _actor(db, "Voter", "neighbor", street="2 Elm St", zip_code="52242")
        db.exec(
            text(
                "UPDATE address SET zip_plus4 = '0005' WHERE user_id = :id"
            ).bindparams(id=voter.user_id)
        )
        db.exec(
            text(
                "UPDATE address SET zip_plus4 = '0050' WHERE user_id = :id"
            ).bindparams(id=neighbor.user_id)
        )
    return World(admin, manager, other, voter, neighbor)


def add_election(
    election_id: int, name: str, window: tuple[str, str], precincts: list[int]
) -> None:
    with DBService.transaction() as db:
        db.exec(
            text(
                "INSERT INTO election (election_id, name, start_date, end_date) "
                "VALUES (:id, :name, :start, :end)"
            ).bindparams(id=election_id, name=name, start=window[0], end=window[1])
        )
        for precinct_id in precincts:
            db.exec(
                text("INSERT INTO election_precinct VALUES (:e, :p)").bindparams(
                    e=election_id, p=precinct_id
                )
            )


def precinct_of(user_id: int) -> int | None:
    return DBService.execute(
        text("SELECT precinct_id FROM account WHERE user_id = :id").bindparams(
            id=user_id
        )
    ).scalar_one()


def audit_actions(*, table: str | None = None) -> list[str]:
    query = "SELECT action FROM audit_event"
    if table:
        query += f" WHERE table_name = '{table}'"
    return [row[0] for row in DBService.execute(text(query + " ORDER BY audit_id"))]


def post(
    path: str, actor: Actor, scope: str, **fields: Any
) -> tuple[int, dict[str, str], str]:
    fields.setdefault("csrf_token", generate_csrf_token(actor.token, scope))
    status, headers, body = simulate_request("POST", path, fields, actor.cookie)
    return status, dict(headers), body.decode()


def get(path: str, actor: Actor | None) -> tuple[int, str]:
    status, _, body = simulate_request(
        "GET", path, None, actor.cookie if actor else None
    )
    return status, body.decode()
