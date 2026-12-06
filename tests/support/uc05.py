"""UC05 fixtures and reusable assertions for public API tests."""

from datetime import datetime
from typing import Any, NamedTuple

from sqlmodel import select, update
import pytest

from models.auditing.audit import Audit
from models.dbservice import DBService
from models.elections.election import Election
from models.elections.election_precinct import ElectionPrecinct
from models.geographic import City, Constituency, County, Precinct, State
from models.users.account import Account
from models.users.address import Address
from models.users.user import User
from services.security.hashing import generate_csrf_token, hash_password
from support.database import reset_test_data
from support.http import simulate_request
from support.records import account

PASSWORD_HASH = hash_password("plan-password", bytes.fromhex("33" * 16))
ADMIN, POLL, VOTER, SUSPENDED = "geo-admin", "geo-poll", "geo-voter", "geo-suspended"
NEW, EDIT, DELETE = "/geography/new", "/geography/edit", "/geography/delete"
DENIED = ((POLL, 403), (VOTER, 403), (SUSPENDED, 401), (None, 401))
GEOGRAPHY_MODELS = {
    "state": State,
    "county": County,
    "city": City,
    "precinct": Precinct,
    "constituency": Constituency,
}
LEVELS = """
state|State|state|state_id|state_name|||||Iowa|Nebraska|Iowa|Zed
county|County|county|county_id|county_name|state_id|state|Iowa|Nebraska|Johnson|Linn|Johnson|Tempshire
city|City|city|city_id|city_name|county_id|county|Johnson|Linn|Iowa City|Coralville|Iowa City|Cedar Rapids
precinct|Precinct|precinct|precinct_id|precinct_name|city_id|city|Iowa City|Coralville|Precinct 2|Precinct 1|Precinct 1|Precinct 2
constituency|Electoral Constituency|electoral_constituency|constituency_id|constituency_name|city_id|city|Iowa City|Coralville|District 2|District 1|District 1|District 2
"""


class Unit(NamedTuple):
    level: str
    label: str
    table: str
    id: str
    name: str
    parent_column: str
    parent_level: str
    default: str
    other: str
    existing: str
    sibling: str
    busy: str
    free: str

    @property
    def duplicate(self) -> bytes:
        where = f" in this {self.parent_level}" if self.parent_level else ""
        return f"A {self.noun} with this name already exists{where}".encode()

    @property
    def noun(self) -> str:
        return self.label.split()[-1].lower()


UNITS = {u.level: u for u in (Unit(*r.split("|")) for r in LEVELS.strip().splitlines())}


@pytest.fixture(autouse=True)
def geography_data(test_schema):
    """Give each test an independent account graph and geographic hierarchy."""
    reset_test_data()
    with DBService.transaction() as session:
        for name, email, role, status, token in [
            ("Geo Administrator", "geo-admin", "Administrator", "Approved", ADMIN),
            ("Geo Poll Manager", "geo-poll", "Poll Manager", "Approved", POLL),
            ("Geo Voter", "geo-voter", "Voter", "Approved", VOTER),
            ("Geo Suspended", "geo-suspended", "Poll Manager", "Suspended", SUSPENDED),
        ]:
            record = account(
                session,
                name=name,
                email=f"{email}@example.com",
                password_hash=PASSWORD_HASH,
                role=role,
                status=status,
                token=token,
            )
            if email == "geo-voter":
                voter_id = record.user_id
        session.add_all(
            [
                State(state_id=1, state_code="IA", state_name="Iowa"),
                State(state_id=2, state_code="NE", state_name="Nebraska"),
                State(state_id=3, state_code="ZZ", state_name="Zed"),
            ]
        )
        session.flush()
        session.add_all(
            [
                County(county_id=1, state_id=1, county_name="Johnson"),
                County(county_id=2, state_id=1, county_name="Linn"),
                County(county_id=3, state_id=2, county_name="Douglas"),
                County(county_id=4, state_id=1, county_name="Tempshire"),
            ]
        )
        session.flush()
        session.add_all(
            [
                City(city_id=1, county_id=1, city_name="Iowa City"),
                City(city_id=2, county_id=1, city_name="Coralville"),
                City(city_id=3, county_id=2, city_name="Cedar Rapids"),
                City(city_id=4, county_id=3, city_name="Omaha"),
            ]
        )
        session.flush()
        session.add_all(
            [
                Constituency(
                    constituency_id=1, city_id=1, constituency_name="District 1"
                ),
                Constituency(
                    constituency_id=2, city_id=1, constituency_name="District 2"
                ),
                Constituency(
                    constituency_id=3, city_id=4, constituency_name="District 1"
                ),
            ]
        )
        session.flush()
        session.add_all(
            [
                Precinct(
                    precinct_id=1,
                    city_id=1,
                    constituency_id=1,
                    precinct_name="Precinct 1",
                ),
                Precinct(precinct_id=2, city_id=1, precinct_name="Precinct 2"),
                Precinct(precinct_id=3, city_id=2, precinct_name="Precinct 3"),
            ]
        )
        session.flush()
        election = Election(
            name="Test", start_date=datetime(2030, 1, 1), end_date=datetime(2030, 1, 2)
        )
        session.add(election)
        session.flush()
        session.add(ElectionPrecinct(election_id=election.election_id, precinct_id=1))
        session.add(Address(user_id=voter_id, city_id=1, street="1 Main St"))
        session.exec(
            update(Account).where(Account.user_id == voter_id).values(precinct_id=1)
        )


def _get(path: str, token: str | None = ADMIN) -> tuple[int, bytes]:
    cookie = f"session_token={token}" if token else None
    status, _, body = simulate_request("GET", path, cookie=cookie)
    return status, body


def _post(path: str, fields: dict, token: str | None = ADMIN, csrf: Any = None):
    form = {**fields, "csrf_token": csrf or generate_csrf_token(token, path)}
    cookie = f"session_token={token}" if token else None
    status, _, body = simulate_request("POST", path, form, cookie)
    return status, body


def _id(level: str, name: str, parent: str | None = None) -> int:
    u = UNITS[level]
    model = GEOGRAPHY_MODELS[level]
    statement = select(getattr(model, u.id)).where(getattr(model, u.name) == name)
    if parent:
        statement = statement.where(
            getattr(model, u.parent_column) == _id(u.parent_level, parent)
        )
    return DBService.execute(statement).one()


def _col(level: str, unit_id: int, column: str) -> Any:
    model, unit = GEOGRAPHY_MODELS[level], UNITS[level]
    return DBService.execute(
        select(getattr(model, column)).where(getattr(model, unit.id) == unit_id)
    ).first()


def _dump() -> list:
    return [
        [
            row.model_dump()
            for row in DBService.execute(
                select(model).order_by(*model.__table__.primary_key.columns)
            ).all()
        ]
        for model in (State, County, City, Constituency, Precinct, Audit)
    ]


def _events() -> list[Audit]:
    return DBService.execute(select(Audit).order_by(Audit.audit_id)).all()


def _user(email: str) -> int:
    return DBService.execute(select(User.user_id).where(User.email == email)).one()


def _td(text: str) -> bytes:
    return f"<td>{text}</td>".encode()


def _add(level: str, name: str, parent: str | None = None, **extra: str) -> dict:
    u, fields = UNITS[level], {"level": level, "name": name, **extra}
    if u.parent_level:
        fields["parent_id"] = str(_id(u.parent_level, parent or u.default))
    return {"code": "ut", **fields} if level == "state" else fields


def _edit(level: str, unit_id: int, name: str, **extra: str) -> dict:
    fields = {"level": level, "unit_id": str(unit_id), "name": name, **extra}
    if level == "state":
        fields.setdefault("code", _col(level, unit_id, "state_code"))
    return fields


def _delete(level: str, unit_id: int) -> dict:
    return {"level": level, "unit_id": str(unit_id)}


def _busy(level: str) -> int:
    return _id(level, UNITS[level].busy, UNITS[level].default or None)


def _free(level: str) -> int:
    return _id(level, UNITS[level].free)


def _relationships() -> list:
    """Snapshot foreign-key values independently of the update API."""
    statements = (
        select(County.county_id, County.state_id).order_by(County.county_id),
        select(City.city_id, City.county_id).order_by(City.city_id),
        select(
            Precinct.precinct_id, Precinct.city_id, Precinct.constituency_id
        ).order_by(Precinct.precinct_id),
        select(Constituency.constituency_id, Constituency.city_id).order_by(
            Constituency.constituency_id
        ),
        select(Account.user_id, Account.precinct_id).order_by(Account.user_id),
        select(ElectionPrecinct.election_id, ElectionPrecinct.precinct_id).order_by(
            ElectionPrecinct.election_id
        ),
        select(Address.user_id, Address.city_id).order_by(Address.user_id),
    )
    return [DBService.execute(statement).all() for statement in statements]
