"""S3-UC02: election, race and candidate setup through the public pages."""

from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode

import pytest
from sqlmodel import select

from models.auditing.audit import Audit
from models.dbservice import DBService
from models.elections import (
    Candidate,
    Election,
    ElectionPrecinct,
    Race,
    RaceApplicability,
)
from models.elections.ballot import Ballot
from models.geographic import City, Constituency, County, Precinct, State
from models.users.user import User
from services.security.hashing import generate_csrf_token, hash_password
from support.database import reset_test_data
from support.http import simulate_request
from support.records import account

PASSWORD_HASH = hash_password("plan-password", bytes.fromhex("44" * 16))
ADMIN, POLL, VOTER, SUSPENDED = (
    "election-admin",
    "election-poll",
    "election-voter",
    "election-suspended",
)
E_NEW, E_EDIT = "/elections/new", "/elections/edit"
R_NEW, R_EDIT = "/elections/races/new", "/elections/races/edit"
C_NEW, C_EDIT = "/elections/candidates/new", "/elections/candidates/edit"
DELETE = "/elections/delete"
DENIED = ((VOTER, 403), (SUSPENDED, 401), (None, 401))
FUTURE = (date.today() + timedelta(days=30)).isoformat()
MODELS = (Election, ElectionPrecinct, Race, RaceApplicability, Candidate, Audit)


@pytest.fixture(autouse=True)
def election_setup(test_schema: None) -> None:
    """Give each test accounts, geography, three elections, races and a candidate."""
    reset_test_data()
    with DBService.transaction() as session:
        for name, role, status, token in (
            ("Election Administrator", "Administrator", "Approved", ADMIN),
            ("Election Poll Manager", "Poll Manager", "Approved", POLL),
            ("Election Voter", "Voter", "Approved", VOTER),
            ("Election Suspended", "Poll Manager", "Suspended", SUSPENDED),
        ):
            account(
                session,
                name=name,
                email=f"{token}@example.com",
                password_hash=PASSWORD_HASH,
                role=role,
                status=status,
                token=token,
            )
        session.add(State(state_id=1, state_code="IA", state_name="Iowa"))
        session.flush()
        session.add(County(county_id=1, state_id=1, county_name="Johnson"))
        session.flush()
        session.add_all(
            [
                City(city_id=1, county_id=1, city_name="Iowa City"),
                City(city_id=2, county_id=1, city_name="Coralville"),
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
            ]
        )
        session.flush()
        session.add_all(
            [
                Precinct(precinct_id=1, city_id=1, precinct_name="Precinct 1"),
                Precinct(precinct_id=2, city_id=1, precinct_name="Precinct 2"),
                Precinct(precinct_id=3, city_id=2, precinct_name="Precinct 3"),
            ]
        )
        session.flush()
        elections = {
            "Spring Primary": (datetime(2030, 5, 1), "Scheduled", (1, 2)),
            "Fall General": (datetime(2030, 11, 5), "Scheduled", (3,)),
            "Open Election": (datetime(2030, 1, 1), "Open", (1,)),
        }
        ids = {}
        for name, (day, status, precincts) in elections.items():
            election = Election(
                name=name,
                start_date=day.replace(hour=7),
                end_date=day.replace(hour=20),
                election_status=status,
            )
            session.add(election)
            session.flush()
            ids[name] = election.election_id
            session.add_all(
                ElectionPrecinct(election_id=election.election_id, precinct_id=pid)
                for pid in precincts
            )
        session.flush()
        races = (
            ("Spring Primary", "Mayor of Iowa City", "Mayor", 1, 4, (1,)),
            ("Spring Primary", "Council Seat A", "City Council", 2, 2, (1, 2)),
            ("Open Election", "Open Mayor Race", "Mayor", 1, 4, (1,)),
        )
        for election_name, title, office, district, term, precincts in races:
            race = Race(
                election_id=ids[election_name],
                name=title,
                office_name=office,
                constituency_id=district,
                term_length_years=term,
            )
            session.add(race)
            session.flush()
            session.add_all(
                RaceApplicability(
                    election_id=ids[election_name],
                    precinct_id=pid,
                    race_id=race.race_id,
                )
                for pid in precincts
            )
            if title == "Mayor of Iowa City":
                session.flush()
                session.add(
                    Candidate(
                        race_id=race.race_id,
                        name="Alice Example",
                        party_affiliation="Union Party",
                        biography="Long-time resident.",
                        platform_summary="Fix the roads.",
                    )
                )


def _get(path: str, token: str | None = ADMIN) -> tuple[int, bytes]:
    cookie = f"session_token={token}" if token else None
    status, _, body = simulate_request("GET", path, cookie=cookie)
    return status, body


def _post(path: str, fields: dict, token: str | None = ADMIN, csrf: Any = None):
    pairs: list[tuple[str, str]] = []
    for name, value in fields.items():
        values = value if isinstance(value, (list, tuple)) else [value]
        pairs.extend((name, str(item)) for item in values)
    pairs.append(("csrf_token", csrf or generate_csrf_token(token, path)))
    cookie = f"session_token={token}" if token else None
    status, _, body = simulate_request("POST", path, urlencode(pairs), cookie)
    return status, body


def _one(statement: Any) -> Any:
    return DBService.execute(statement).one()


def _election(name: str) -> int:
    return _one(select(Election.election_id).where(Election.name == name))


def _race(title: str) -> int:
    return _one(select(Race.race_id).where(Race.name == title))


def _candidate(name: str) -> int:
    return _one(select(Candidate.candidate_id).where(Candidate.name == name))


def _precinct(name: str) -> int:
    return _one(select(Precinct.precinct_id).where(Precinct.precinct_name == name))


def _constituency(name: str) -> int:
    return _one(
        select(Constituency.constituency_id).where(
            Constituency.constituency_name == name
        )
    )


def _stored(model: Any, key: str, value: int) -> Any:
    return _one(select(model).where(getattr(model, key) == value))


def _election_precincts(election_id: int) -> list[int]:
    return ElectionPrecinct.precinct_ids_for_election(election_id)


def _race_precincts(race_id: int) -> list[int]:
    race = _stored(Race, "race_id", race_id)
    return RaceApplicability.precinct_ids_for_race(race.election_id, race_id)


def _dump() -> list:
    return [
        [row.model_dump() for row in DBService.execute(select(model)).all()]
        for model in MODELS
    ]


def _events() -> list[Audit]:
    return DBService.execute(select(Audit).order_by(Audit.audit_id)).all()


def _user(email: str) -> int:
    return _one(select(User.user_id).where(User.email == email))


def _td(text: str) -> bytes:
    return f"<td>{text}</td>".encode()


def _election_fields(title: str, precincts: tuple[str, ...], **extra: Any) -> dict:
    fields = {
        "title": title,
        "polling_date": FUTURE,
        "start_time": "07:00",
        "end_time": "20:00",
        "precinct_ids": [str(_precinct(name)) for name in precincts],
    }
    fields.update(extra)
    return fields


def _race_fields(title: str, precincts: tuple[str, ...], **extra: Any) -> dict:
    fields = {
        "election_id": str(_election("Spring Primary")),
        "constituency_id": str(_constituency("District 1")),
        "office_name": "Treasurer",
        "race_title": title,
        "term_length": "4",
        "precinct_ids": [str(_precinct(name)) for name in precincts],
    }
    fields.update(extra)
    return fields


def _candidate_fields(name: str, **extra: Any) -> dict:
    fields = {
        "race_id": str(_race("Council Seat A")),
        "full_name": name,
        "party_affiliation": "Harbor Party",
        "biography": "A biography.",
        "platform_summary": "A platform.",
    }
    fields.update(extra)
    return fields


@pytest.mark.parametrize("token", [ADMIN, POLL])
def test_staff_see_each_tab_and_its_records(token: str) -> None:
    expected = token == ADMIN
    status, body = _get("/elections", token)
    assert status == 200 and b'id="tab-heading">Elections<' in body
    assert _td("Spring Primary") in body and _td("Fall General") in body
    assert _td("Open Election") in body and _td("Scheduled") in body
    assert (b'href="/elections/new"' in body) is expected
    spring = _election("Spring Primary")
    assert f'href="/elections?tab=races&amp;election_id={spring}"'.encode() in body
    status, body = _get(f"/elections?tab=races&election_id={spring}", token)
    assert status == 200 and _td("Mayor of Iowa City") in body
    assert _td("Council Seat A") in body and _td("Open Mayor Race") not in body
    assert (b'href="/elections/races/new"' in body) is expected
    race = _race("Mayor of Iowa City")
    assert f'href="/elections?tab=candidates&amp;race_id={race}"'.encode() in body
    status, body = _get(f"/elections?tab=candidates&race_id={race}", token)
    assert status == 200 and _td("Alice Example") in body
    assert _td("Union Party") in body
    assert (b'href="/elections/candidates/new"' in body) is expected


def test_lists_filter_and_reject_bad_filters() -> None:
    _, body = _get("/elections?status=Scheduled")
    assert _td("Spring Primary") in body and _td("Open Election") not in body
    _, body = _get("/elections?date=2030-05-01")
    assert _td("Spring Primary") in body and _td("Fall General") not in body
    _, body = _get("/elections?q=spring")
    assert _td("Spring Primary") in body and _td("Open Election") not in body
    spring = _election("Spring Primary")
    _, body = _get(f"/elections?tab=races&election_id={spring}")
    assert _td("Council Seat A") in body and _td("Open Mayor Race") not in body
    _, body = _get("/elections?tab=races&office=council")
    assert _td("Council Seat A") in body and _td("Mayor of Iowa City") not in body
    _, body = _get("/elections?tab=candidates")
    assert b"Select a race" in body and _td("Alice Example") not in body
    for url in (
        "/elections?status=Bogus",
        "/elections?date=not-a-date",
        "/elections?tab=races&election_id=abc",
        "/elections?tab=candidates&race_id=0",
        "/elections?tab=ballots",
    ):
        assert _get(url)[0] == 400


def test_voters_visitors_and_poll_managers_cannot_change_anything() -> None:
    before, spring = _dump(), _election("Spring Primary")
    pages = (
        "/elections",
        E_NEW,
        f"{E_EDIT}?election_id={spring}",
        R_NEW,
        f"{R_EDIT}?race_id={_race('Mayor of Iowa City')}",
        C_NEW,
        f"{C_EDIT}?candidate_id={_candidate('Alice Example')}",
    )
    forms = {
        E_NEW: _election_fields("Blocked Election", ("Precinct 1",)),
        R_NEW: _race_fields("Blocked Race", ("Precinct 1",)),
        C_NEW: _candidate_fields("Blocked Candidate"),
    }
    for token, expected in DENIED:
        for url in pages:
            status, body = _get(url, token)
            assert status == expected and b"Spring Primary" not in body
        for path, fields in forms.items():
            assert _post(path, fields, token)[0] == expected
    for url in pages[1:]:
        assert _get(url, POLL)[0] == 403
    for path, fields in forms.items():
        assert _post(path, fields, POLL)[0] == 403
    assert _dump() == before


def test_add_election_saves_title_times_and_precincts() -> None:
    fields = _election_fields("  Summer   Special ", ("Precinct 1", "Precinct 3"))
    status, body = _post(E_NEW, fields)
    assert status == 201 and b"Election Summer Special was saved." in body
    saved = _stored(Election, "election_id", _election("Summer Special"))
    assert saved.election_status == "Scheduled"
    assert saved.created_by == _user(f"{ADMIN}@example.com")
    assert saved.start_date == datetime.fromisoformat(f"{FUTURE} 07:00:00")
    assert saved.end_date == datetime.fromisoformat(f"{FUTURE} 20:00:00")
    assert _election_precincts(saved.election_id) == sorted(
        (_precinct("Precinct 1"), _precinct("Precinct 3"))
    )
    _, body = _get("/elections")
    assert _td("Summer Special") in body
    assert f'datetime="{FUTURE}T07:00:00Z"'.encode() in body
    assert f'datetime="{FUTURE}T20:00:00Z"'.encode() in body
    assert f"{FUTURE} 07:00 UTC</time>".encode() in body
    assert f"{FUTURE} 20:00 UTC</time>".encode() in body


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"title": " "}, b"Election title is required"),
        ({"title": "x" * 256}, b"must be at most 255 characters"),
        ({"polling_date": "not-a-date"}, b"Enter the polling date as YYYY-MM-DD"),
        ({"polling_date": "2020-01-01"}, b"The polling date cannot be in the past"),
        ({"end_time": "06:00"}, b"The end time must be after the start time"),
        ({"start_time": "7am"}, b"Enter the start time as HH:MM"),
        ({"precinct_ids": []}, b"Select at least one precinct"),
        ({"precinct_ids": ["abc"]}, b"Select precincts from the list"),
        ({"precinct_ids": ["999999"]}, b"Select precincts from the list"),
        ({"precinct_ids": ["same", "same"]}, b"Select precincts from the list"),
    ],
)
def test_invalid_election_input_is_highlighted_and_nothing_is_saved(
    change: dict, message: bytes
) -> None:
    before = _dump()
    fields = {**_election_fields("Valid Election", ("Precinct 1",)), **change}
    status, body = _post(E_NEW, fields)
    assert status == 400 and message in body
    assert b'aria-invalid="true"' in body and b"highlighted fields" in body
    assert _dump() == before


def test_duplicate_election_titles_are_rejected() -> None:
    before, duplicate = _dump(), b"An election with this title already exists"
    status, body = _post(E_NEW, _election_fields("Fall General", ("Precinct 1",)))
    assert status == 409 and duplicate in body
    fields = _election_fields(
        "fall general".title(),
        ("Precinct 1", "Precinct 2"),
        election_id=str(_election("Spring Primary")),
    )
    status, body = _post(E_EDIT, fields)
    assert status == 409 and duplicate in body
    assert _dump() == before


def test_edit_election_updates_precincts_and_reports_no_change() -> None:
    spring = _election("Spring Primary")
    fields = _election_fields(
        "Spring Runoff",
        ("Precinct 2", "Precinct 3"),
        end_time="21:00",
        election_id=str(spring),
    )
    status, body = _post(E_EDIT, fields)
    assert status == 200 and b"Election Spring Runoff was updated." in body
    saved = _stored(Election, "election_id", spring)
    assert saved.name == "Spring Runoff"
    assert saved.end_date == datetime.fromisoformat(f"{FUTURE} 21:00:00")
    assert _election_precincts(spring) == sorted(
        (_precinct("Precinct 2"), _precinct("Precinct 3"))
    )
    status, body = _post(E_EDIT, fields)
    assert status == 200 and b"Election Spring Runoff was not changed." in body
    assert len(_events()) == 1
    _, form = _get(f"{E_EDIT}?election_id={spring}")
    assert b'value="Spring Runoff"' in form and b"Remove" in form


def test_an_opened_election_can_no_longer_be_edited() -> None:
    before = _dump()
    fields = _election_fields(
        "Renamed Open", ("Precinct 1",), election_id=str(_election("Open Election"))
    )
    status, body = _post(E_EDIT, fields)
    assert status == 409
    assert b"This election has opened and can no longer be edited" in body
    assert _post(E_EDIT, {**fields, "election_id": "999999"})[0] == 404
    assert _dump() == before


def test_add_race_saves_only_precincts_inside_its_election() -> None:
    status, body = _post(R_NEW, _race_fields("Treasurer Race", ("Precinct 3",)))
    assert status == 400
    assert b"Pick precincts that take part in this election" in body
    status, body = _post(
        R_NEW, _race_fields("Treasurer Race", ("Precinct 1", "Precinct 2"))
    )
    assert status == 201 and b"Race Treasurer Race was saved." in body
    race = _stored(Race, "race_id", _race("Treasurer Race"))
    assert race.election_id == _election("Spring Primary")
    assert race.constituency_id == _constituency("District 1")
    assert race.term_length_years == 4 and race.unopposed
    assert _race_precincts(race.race_id) == sorted(
        (_precinct("Precinct 1"), _precinct("Precinct 2"))
    )
    _, body = _get("/elections?tab=races")
    assert _td("Treasurer Race") in body and _td("Yes") in body


def test_duplicate_race_titles_are_rejected_within_one_election() -> None:
    duplicate = b"A race with this title already exists in this election"
    status, body = _post(R_NEW, _race_fields("Mayor of Iowa City", ("Precinct 1",)))
    assert status == 409 and duplicate in body
    fields = _race_fields(
        "mayor of iowa city".title(),
        ("Precinct 1", "Precinct 2"),
        race_id=str(_race("Council Seat A")),
    )
    status, body = _post(R_EDIT, fields)
    assert status == 409 and duplicate in body
    fields = _race_fields(
        "Mayor of Iowa City",
        ("Precinct 3",),
        election_id=str(_election("Fall General")),
    )
    assert _post(R_NEW, fields)[0] == 201


def test_a_race_is_updated_in_place_and_cannot_be_moved() -> None:
    council = _race("Council Seat A")
    fields = _race_fields(
        "Council Seat A",
        ("Precinct 1",),
        constituency_id=str(_constituency("District 2")),
        office_name="City Council",
        term_length="3",
        race_id=str(council),
    )
    status, body = _post(R_EDIT, fields)
    assert status == 200 and b"Race Council Seat A was updated." in body
    assert _stored(Race, "race_id", council).term_length_years == 3
    assert _race_precincts(council) == [_precinct("Precinct 1")]
    status, body = _post(
        R_EDIT, {**fields, "election_id": str(_election("Fall General"))}
    )
    assert status == 400 and b"A race cannot be moved to another election" in body
    status, body = _post(
        R_EDIT, {**fields, "constituency_id": str(_constituency("District 1"))}
    )
    assert status == 400 and b"A race cannot be moved to another constituency" in body
    assert _post(R_EDIT, {**fields, "race_id": "999999"})[0] == 404


def test_candidates_fill_a_race_and_clear_its_unopposed_flag() -> None:
    mayor = _race("Mayor of Iowa City")
    assert _stored(Race, "race_id", mayor).unopposed
    fields = _candidate_fields("Bob Sample", race_id=str(mayor))
    status, body = _post(C_NEW, fields)
    assert status == 201 and b"Candidate Bob Sample was saved." in body
    assert not _stored(Race, "race_id", mayor).unopposed
    _, body = _get(f"/elections?tab=candidates&race_id={mayor}")
    assert _td("Alice Example") in body and _td("Bob Sample") in body
    _, body = _get("/elections?tab=races")
    assert _td("No") in body
    status, body = _post(C_NEW, _candidate_fields("Alice Example", race_id=str(mayor)))
    assert status == 409
    assert b"A candidate with this name already exists in this race" in body
    before = _dump()
    status, body = _post(
        C_NEW, _candidate_fields("Late Entry", race_id=str(_race("Open Mayor Race")))
    )
    assert status == 400
    assert b"This election has opened and can no longer be changed" in body
    assert _dump() == before


def test_candidate_edits_update_the_profile_and_cannot_move_them() -> None:
    alice = _candidate("Alice Example")
    fields = _candidate_fields(
        "Alice Example",
        party_affiliation="",
        biography="Updated biography.",
        platform_summary="Updated platform.",
        candidate_id=str(alice),
        race_id=str(_race("Mayor of Iowa City")),
    )
    status, body = _post(C_EDIT, fields)
    assert status == 200 and b"Candidate Alice Example was updated." in body
    saved = _stored(Candidate, "candidate_id", alice)
    assert saved.biography == "Updated biography."
    assert not saved.party_affiliation
    status, body = _post(C_EDIT, fields)
    assert status == 200 and b"Candidate Alice Example was not changed." in body
    status, body = _post(C_EDIT, {**fields, "race_id": str(_race("Council Seat A"))})
    assert status == 400 and b"A candidate cannot be moved to another race" in body
    assert _post(C_EDIT, {**fields, "candidate_id": "999999"})[0] == 404


def test_forged_or_missing_form_tokens_are_refused() -> None:
    before = _dump()
    forms = {
        E_NEW: _election_fields("Token Election", ("Precinct 1",)),
        R_NEW: _race_fields("Token Race", ("Precinct 1",)),
        C_NEW: _candidate_fields("Token Candidate"),
    }
    for path, fields in forms.items():
        other = next(p for p in forms if p != path)
        for csrf in (
            "bad",
            generate_csrf_token(ADMIN, other),
            generate_csrf_token(POLL, path),
        ):
            status, body = _post(path, fields, ADMIN, csrf)
            assert status == 403 and b"Invalid or expired form" in body
        assert (
            simulate_request("POST", path, fields, f"session_token={ADMIN}")[0] == 403
        )
    assert _dump() == before


def test_audit_log_records_every_change_and_only_changes() -> None:
    admin = _user(f"{ADMIN}@example.com")
    assert _post(E_NEW, _election_fields("Audited Election", ("Precinct 1",)))[0] == 201
    audited = _election("Audited Election")
    fields = _election_fields(
        "Audited Election", ("Precinct 2",), election_id=str(audited)
    )
    assert _post(E_EDIT, fields)[0] == 200
    assert _post(E_EDIT, fields)[0] == 200
    assert _post(R_NEW, _race_fields("Audited Race", ("Precinct 1",)))[0] == 201
    assert _post(C_NEW, _candidate_fields("Audited Candidate"))[0] == 201
    events = _events()
    assert [event.action for event in events] == [
        "election_created",
        "election_updated",
        "race_created",
        "candidate_created",
    ]
    assert all(event.actor_user_id == admin for event in events)
    assert all(event.affected_user_id is None for event in events)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    assert all((now - event.occurred_at).total_seconds() < 60 for event in events)
    assert events[0].table_name == "election"
    assert events[0].row_id == audited
    assert "title=Audited Election" in (events[0].redacted_change_summary or "")
    assert "precincts:" in (events[1].redacted_change_summary or "")
    assert events[2].table_name == "race"
    assert events[3].table_name == "candidate"
    assert events[3].row_id == _candidate("Audited Candidate")


def _delete(kind: str, record_id: int) -> dict:
    return {"kind": kind, "record_id": str(record_id)}


def test_edit_forms_link_to_their_delete_pages() -> None:
    pages = {
        f"{E_EDIT}?election_id={_election('Spring Primary')}": (
            "elections",
            "election",
        ),
        f"{R_EDIT}?race_id={_race('Council Seat A')}": ("races", "race"),
        f"{C_EDIT}?candidate_id={_candidate('Alice Example')}": (
            "candidates",
            "candidate",
        ),
    }
    for url, (kind, noun) in pages.items():
        _, body = _get(url)
        record = url.rsplit("=", 1)[1]
        assert f"/elections/delete?kind={kind}&amp;record_id={record}".encode() in body
        assert f"Delete {noun}</a>".encode() in body
    _, body = _get(E_NEW)
    assert b"delete-link" not in body


def test_deleting_an_election_removes_its_races_and_candidates() -> None:
    spring = _election("Spring Primary")
    status, body = _get(f"/elections/delete?kind=elections&record_id={spring}")
    assert status == 200 and b"Are you sure you want to delete election" in body
    assert b"Delete</button>" in body
    status, body = _post(DELETE, _delete("elections", spring))
    assert status == 200 and b"Election Spring Primary was deleted." in body
    assert (
        DBService.execute(select(Election).where(Election.election_id == spring)).all()
        == []
    )
    assert _election_precincts(spring) == []
    assert DBService.execute(select(Race).where(Race.election_id == spring)).all() == []
    assert DBService.execute(select(Candidate)).all() == []
    _, body = _get("/elections")
    assert _td("Spring Primary") not in body and _td("Fall General") in body
    event = _events()[-1]
    assert event.action == "election_deleted" and event.row_id == spring
    assert event.table_name == "election"
    assert "title=Spring Primary" in (event.redacted_change_summary or "")
    assert _get(f"/elections/delete?kind=elections&record_id={spring}")[0] == 404
    assert _post(DELETE, _delete("elections", spring))[0] == 404


def test_deleting_a_race_removes_its_candidates_and_precinct_links() -> None:
    mayor = _race("Mayor of Iowa City")
    status, body = _post(DELETE, _delete("races", mayor))
    assert status == 200 and b"Race Mayor of Iowa City was deleted." in body
    assert DBService.execute(select(Race).where(Race.race_id == mayor)).all() == []
    assert DBService.execute(select(Candidate)).all() == []
    assert (
        DBService.execute(
            select(RaceApplicability).where(RaceApplicability.race_id == mayor)
        ).all()
        == []
    )
    assert _race("Council Seat A")
    event = _events()[-1]
    assert event.action == "race_deleted" and event.table_name == "race"
    assert event.row_id == mayor


def test_deleting_a_candidate_makes_a_lone_candidate_race_unopposed_again() -> None:
    mayor = _race("Mayor of Iowa City")
    assert _post(C_NEW, _candidate_fields("Bob Sample", race_id=str(mayor)))[0] == 201
    assert not _stored(Race, "race_id", mayor).unopposed
    bob = _candidate("Bob Sample")
    status, body = _post(DELETE, _delete("candidates", bob))
    assert status == 200 and b"Candidate Bob Sample was deleted." in body
    assert _stored(Race, "race_id", mayor).unopposed
    assert _candidate("Alice Example")
    event = _events()[-1]
    assert event.action == "candidate_deleted" and event.row_id == bob
    assert event.table_name == "candidate"


def test_opened_elections_and_their_records_cannot_be_deleted() -> None:
    targets = {
        "elections": _election("Open Election"),
        "races": _race("Open Mayor Race"),
    }
    before = _dump()
    for kind, record in targets.items():
        status, body = _get(f"/elections/delete?kind={kind}&record_id={record}")
        assert status == 200
        assert b"has opened and can no longer be deleted" in body
        assert b"Delete</button>" not in body
        status, body = _post(DELETE, _delete(kind, record))
        assert status == 409
        assert b"has opened and can no longer be deleted" in body
    assert _dump() == before


def test_an_election_with_a_retained_ballot_cannot_be_deleted() -> None:
    spring = _election("Spring Primary")
    with DBService.transaction() as session:
        session.add(Ballot(election_id=spring, precinct_id=1, snapshot={}))
    status, body = _get(f"/elections/delete?kind=elections&record_id={spring}")
    assert b"has retained ballots and can&#x27;t be deleted" in body
    before = _dump()
    status, body = _post(DELETE, _delete("elections", spring))
    assert status == 409 and b"has retained ballots" in body
    assert _dump() == before


def test_delete_pages_check_roles_tokens_and_ids() -> None:
    spring = _election("Spring Primary")
    before = _dump()
    url = f"/elections/delete?kind=elections&record_id={spring}"
    for token, expected in DENIED + ((POLL, 403),):
        assert _get(url, token)[0] == expected
        assert _post(DELETE, _delete("elections", spring), token)[0] == expected
    for csrf in ("bad", generate_csrf_token(ADMIN, E_EDIT)):
        status, body = _post(DELETE, _delete("elections", spring), ADMIN, csrf)
        assert status == 403 and b"Invalid or expired form" in body
    for kind, record in (("ballots", "1"), ("elections", "abc"), ("races", "0")):
        assert _get(f"/elections/delete?kind={kind}&record_id={record}")[0] == 400
        assert _post(DELETE, {"kind": kind, "record_id": record})[0] == 400
    assert _dump() == before
