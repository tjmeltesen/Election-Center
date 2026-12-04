"""UC04 fixtures and reusable assertions for public API tests."""

from datetime import date
from html import unescape
from typing import Any
from urllib.parse import urlencode
import uuid

from sqlalchemy import inspect
from sqlmodel import select
import pytest

from models.auditing.audit import Audit
from models.dbservice import DBService
from models.geographic import City, County, Precinct, State
from models.users.user import User
from models.voter_search import search_voters, VoterSearchCriteria
from services.security.hashing import hash_password
from support.database import reset_test_data
from support.http import simulate_request
from support.records import account

PASSWORD_HASH = hash_password("plan-password", bytes.fromhex("44" * 16))
ADMIN_TOKEN = "search-admin"
POLL_TOKEN = "search-poll"
VOTER_TOKEN = "search-voter"
TODAY = date(2026, 11, 8)
BULK_VOTERS = 60
CORE_VOTERS = {
    "Alice Anderson",
    "Bob Brown",
    "Carol Clark",
    "Dan Davis",
    "Erin Evans",
    "Frank Anderson",
    "Grace O'Neil",
    "Ivy Under_score",
    "Jack Nobody",
}
TOTAL_VOTERS = len(CORE_VOTERS) + BULK_VOTERS


@pytest.fixture(autouse=True)
def voter_data(test_schema):
    """Seed the same search dataset independently for every scenario."""
    reset_test_data()
    with DBService.transaction() as session:
        session.add_all(
            [
                State(state_id=1, state_code="IA", state_name="Iowa"),
                State(state_id=2, state_code="IL", state_name="Illinois"),
            ]
        )
        session.flush()
        session.add_all(
            [
                County(county_id=1, state_id=1, county_name="Johnson"),
                County(county_id=2, state_id=1, county_name="Linn"),
                County(county_id=3, state_id=2, county_name="Cook"),
            ]
        )
        session.flush()
        session.add_all(
            [
                City(city_id=1, county_id=1, city_name="Iowa City"),
                City(city_id=2, county_id=1, city_name="Coralville"),
                City(city_id=3, county_id=2, city_name="Cedar Rapids"),
                City(city_id=4, county_id=3, city_name="Chicago"),
            ]
        )
        session.flush()
        session.add_all(
            [
                Precinct(precinct_id=i, city_id=city, precinct_name=name)
                for i, city, name in [
                    (1, 1, "IC-1"),
                    (2, 1, "IC-2"),
                    (3, 2, "CV-1"),
                    (4, 3, "CR-1"),
                    (5, 4, "CH-1"),
                ]
            ]
        )
        session.flush()
        for name, email, role, street, token in [
            (
                "Anderson Admin",
                "search-admin",
                "Administrator",
                "1 Admin St",
                ADMIN_TOKEN,
            ),
            ("Pat Anderson", "search-poll", "Poll Manager", "2 Poll St", POLL_TOKEN),
        ]:
            account(
                session,
                name=name,
                email=f"{email}@example.com",
                role=role,
                password_hash=PASSWORD_HASH,
                token=token,
                dob=date(1980, 1, 1),
                street=street,
                zip_code="52240",
                city_id=1,
                precinct_id=1,
            )
        rows = [
            (
                "Alice Anderson",
                "alice",
                "1990-05-01",
                "Approved",
                1,
                1,
                "10 Clinton St",
                "52240",
                "3195550101",
                VOTER_TOKEN,
            ),
            (
                "Bob Brown",
                "bob",
                "2008-11-08",
                "Approved",
                2,
                1,
                "20 Dubuque St",
                "52245",
                "3195550102",
                None,
            ),
            (
                "Carol Clark",
                "carol",
                "2008-11-09",
                "Pending",
                3,
                2,
                "30 First Ave",
                "52241",
                None,
                None,
            ),
            (
                "Dan Davis",
                "dan",
                "1950-01-15",
                "Approved",
                4,
                3,
                "40 Second Ave",
                "52401",
                None,
                None,
            ),
            (
                "Erin Evans",
                "erin",
                "1985-07-20",
                "Suspended",
                5,
                4,
                "50 State St",
                "60601",
                None,
                None,
            ),
            (
                "Frank Anderson",
                "frank",
                "1972-03-03",
                "Denied",
                1,
                1,
                "60 Gilbert St",
                "52240",
                None,
                None,
            ),
            (
                "Grace O'Neil",
                "grace",
                "2000-02-29",
                "Approved",
                3,
                2,
                "70 Fifth St",
                "52241",
                None,
                None,
            ),
            (
                "Ivy Under_score",
                "ivy",
                "1999-12-31",
                "Approved",
                5,
                4,
                "80 Lake St",
                "60601",
                None,
                None,
            ),
            (
                "Jack Nobody",
                "jack",
                None,
                "Pending",
                None,
                None,
                None,
                None,
                None,
                None,
            ),
        ]
        for (
            name,
            email,
            birthday,
            status,
            precinct,
            city,
            street,
            postal,
            phone,
            token,
        ) in rows:
            account(
                session,
                name=name,
                email=f"{email}@example.com",
                password_hash=PASSWORD_HASH,
                status=status,
                dob=date.fromisoformat(birthday) if birthday else None,
                precinct_id=precinct,
                city_id=city,
                street=street,
                zip_code=postal,
                phone=phone,
                carrier="VERIZON" if phone else "Other",
                token=token,
            )
        for number in range(1, BULK_VOTERS + 1):
            account(
                session,
                name=f"Bulk Voter {number:03}",
                email=f"bulk{number:03}@example.com",
                password_hash=PASSWORD_HASH,
                dob=date(1980, 6, 15),
                precinct_id=4,
                city_id=3,
                street=f"{number} Bulk Ave",
                zip_code="52402",
            )


def _id(table: str, column: str, value: str) -> int:
    """Resolve a scenario identity using mapped columns."""
    columns = {
        "state": (State.state_id, State.state_code),
        "county": (County.county_id, County.county_name),
        "city": (City.city_id, City.city_name),
        "precinct": (Precinct.precinct_id, Precinct.precinct_name),
        "voter": (User.user_id, User.name),
    }
    identity, name = columns[table]
    return DBService.execute(select(identity).where(name == value)).one()


def _search(**criteria: Any) -> list[str]:
    """Names on the first page, for criteria that match fewer than one page."""
    result = search_voters(VoterSearchCriteria(**criteria), today=TODAY)
    assert result.total == len(result.voters), "use _all_names for multi-page results"
    return [voter.name for voter in result.voters]


def _all_names(criteria: VoterSearchCriteria, sort: str, direction: str) -> list[str]:
    first = search_voters(criteria, sort=sort, direction=direction, today=TODAY)
    names = [voter.name for voter in first.voters]
    for page in range(2, first.pages + 1):
        result = search_voters(
            criteria, page=page, sort=sort, direction=direction, today=TODAY
        )
        names.extend(voter.name for voter in result.voters)
    return names


def _page(
    query: dict[str, str] | None = None, token: str | None = ADMIN_TOKEN
) -> tuple[int, str]:
    path = f"/voters?{urlencode(query)}" if query else "/voters"
    status, _, body = simulate_request(
        "GET", path, cookie=f"session_token={token}" if token else None
    )
    return status, body.decode("utf-8")


def _result_rows(body: str) -> int:
    tbody = body.split('<tbody id="voters">', 1)
    return tbody[1].split("</tbody>", 1)[0].count("<tr>") if len(tbody) == 2 else 0


def _profile(
    user_id: int | str, token: str | None = ADMIN_TOKEN, **search: str
) -> tuple[int, str]:
    query = urlencode({"user_id": user_id, **search})
    status, _, body = simulate_request(
        "GET",
        f"/voters/profile?{query}",
        cookie=f"session_token={token}" if token else None,
    )
    return status, body.decode("utf-8")


def _fields(body: str) -> dict[str, str]:
    """dt/dd pairs from the profile, unescaped."""
    section = body.split('<dl id="voter-profile">', 1)[1].split("</dl>", 1)[0]
    labels = [part.split("</dt>", 1)[0] for part in section.split("<dt>")[1:]]
    values = [part.split("</dd>", 1)[0] for part in section.split("<dd>")[1:]]
    return {unescape(k): unescape(v) for k, v in zip(labels, values)}


def _audit(token: str = ADMIN_TOKEN) -> list[Audit]:
    actor = "Anderson Admin" if token == ADMIN_TOKEN else "Pat Anderson"
    return DBService.execute(
        select(Audit)
        .where(Audit.actor_user_id == _id("voter", "name", actor))
        .order_by(Audit.audit_id)
    ).all()


def _fresh_start(token: str = ADMIN_TOKEN) -> int:
    """Run a uniquely-named search so the next one can't count as a repeat."""
    _page({"name": f"reset-{uuid.uuid4().hex}"}, token)
    return len(_audit(token))


def _search_indexes() -> set[tuple[str, str]]:
    inspector = inspect(DBService.engine())
    return {
        (table, index["name"])
        for table in inspector.get_table_names()
        for index in inspector.get_indexes(table)
    }
