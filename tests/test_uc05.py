"""UC05 electoral geography checks against one SQL upload."""

import time
from pathlib import Path
from typing import Any, NamedTuple
from unittest import mock

import pytest
from mysql.connector.errors import IntegrityError

from db.init_db import split_statements
from models.auditdata import GeographyAuditData
from models.dbservice import DBService
from services.internal import geographyService
from services.security.hashing import generate_csrf_token, hash_password, hash_token
from support.http import simulate_request
from support.mysql_server import reset_test_data

PASSWORD_HASH = hash_password("plan-password", bytes.fromhex("33" * 16))
ADMIN, POLL, VOTER, SUSPENDED = "geo-admin", "geo-poll", "geo-voter", "geo-suspended"
SUPPORT = Path(__file__).resolve().parent / "support"
NEW, EDIT, DELETE = "/geography/new", "/geography/edit", "/geography/delete"
DENIED = ((VOTER, 403), (SUSPENDED, 401), (None, 401))
WIPE = "address election precinct electoral_constituency city county state audit_event"
DUMP = "state county city electoral_constituency precinct audit_event"

# How each level is stored and which seeded units the checks use:
# default = where a new unit goes, other = a different parent,
# existing and sibling = two units under one parent,
# busy = a unit other records use, free = a unit nothing uses.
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


@pytest.fixture(scope="module", autouse=True)
def test_input(test_schema: None) -> None:
    """Load the support/uc05.sql accounts and sessions once for this module."""
    reset_test_data()
    with DBService.transaction() as cursor:
        cursor.execute("SET @password_hash = %s", (PASSWORD_HASH,))
        for name, token in (("admin", ADMIN), ("poll", POLL), ("voter", VOTER)):
            cursor.execute(f"SET @{name}_token_hash = %s", (hash_token(token),))
        cursor.execute("SET @suspended_token_hash = %s", (hash_token(SUSPENDED),))
        _run("uc05.sql", cursor)


@pytest.fixture(autouse=True)
def geography(test_input: None) -> None:
    """Reload support/uc05_geography.sql and clear the audit log for each check."""
    with DBService.transaction() as cursor:
        cursor.execute("UPDATE account SET precinct_id = NULL")
        for table in WIPE.split():
            cursor.execute(f"DELETE FROM {table}")
        _run("uc05_geography.sql", cursor)


def _run(name: str, cursor: Any) -> None:
    for statement in split_statements((SUPPORT / name).read_text(encoding="utf-8")):
        cursor.execute(statement)


def _get(path: str, token: str | None = ADMIN) -> tuple[int, bytes]:
    cookie = f"session_token={token}" if token else None
    status, _, body = simulate_request("GET", path, cookie=cookie)
    return status, body


def _post(path: str, fields: dict, token: str | None = ADMIN, csrf: Any = None):
    form = {**fields, "csrf_token": csrf or generate_csrf_token(token, path)}
    cookie = f"session_token={token}" if token else None
    status, _, body = simulate_request("POST", path, form, cookie)
    return status, body


def _rows(sql: str, *params: object) -> list[dict]:
    return DBService.get_rows(sql, params)


def _id(level: str, name: str, parent: str | None = None) -> int:
    u = UNITS[level]
    sql = f"SELECT {u.id} AS id FROM {u.table} WHERE {u.name} = %s"
    if parent:
        p = UNITS[u.parent_level]
        sql += f" AND {u.parent_column} = (SELECT {p.id} FROM {p.table} WHERE {p.name} = %s)"
    return int(_rows(sql, name, *([parent] if parent else []))[0]["id"])


def _col(level: str, unit_id: int, column: str) -> Any:
    u = UNITS[level]
    rows = _rows(f"SELECT {column} AS v FROM {u.table} WHERE {u.id} = %s", unit_id)
    return rows[0]["v"] if rows else None


def _dump() -> list:
    return [_rows(f"SELECT * FROM {table} ORDER BY 1") for table in DUMP.split()]


def _events() -> list[dict]:
    return _rows(
        "SELECT *, TIMESTAMPDIFF(SECOND, occurred_at, UTC_TIMESTAMP()) AS age "
        "FROM audit_event ORDER BY audit_id"
    )


def _user(email: str) -> int:
    return _rows("SELECT user_id FROM user_record WHERE email = %s", email)[0][
        "user_id"
    ]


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


@pytest.mark.parametrize("token", [ADMIN, POLL])
def test_staff_open_each_level_and_see_its_units(token: str) -> None:
    assert b"Electoral geography" in _get("/geography", token)[1]
    for level, u in UNITS.items():
        sql = f"SELECT {u.name} AS n FROM {u.table} ORDER BY 1"
        names = [row["n"] for row in _rows(sql)]
        status, body = _get(f"/geography?level={level}", token)
        assert status == 200 and f'id="level-heading">{u.label}<'.encode() in body
        assert all(_td(n) in body for n in names)
        assert body.index(_td(names[0])) < body.index(_td(names[-1]))
        assert f'href="/geography/new?level={level}"'.encode() in body
        assert body.count(f"edit?level={level}&amp;unit_id=".encode()) == len(names)


def test_lists_filter_by_parent_and_reject_bad_filters() -> None:
    _, body = _get(f"/geography?level=county&state_id={_id('state', 'Iowa')}")
    assert _td("Johnson") in body and _td("Linn") in body and _td("Douglas") not in body
    _, body = _get(f"/geography?level=city&county_id={_id('county', 'Johnson')}")
    assert _td("Iowa City") in body and _td("Omaha") not in body
    _, body = _get(f"/geography?level=precinct&city_id={_id('city', 'Iowa City')}")
    assert _td("Precinct 2") in body and _td("Precinct 3") not in body
    for bad in ("abc", "0", "-1", "1 OR 1=1"):
        status, body = _get(f"/geography?level=county&state_id={bad}")
        assert status == 400 and b'id="geography-rows"' not in body


def test_voters_and_visitors_are_blocked() -> None:
    before, unit = _dump(), _id("precinct", "Precinct 2")
    page = f"level=precinct&unit_id={unit}"
    pages = ("/geography", f"{NEW}?level=county", f"{EDIT}?{page}", f"{DELETE}?{page}")
    forms = {
        NEW: _add("county", "Cedar"),
        EDIT: _edit("precinct", unit, "Hacked"),
        DELETE: _delete("precinct", unit),
    }
    for token, expected in DENIED:
        for url in pages:
            status, body = _get(url, token)
            assert status == expected and b"Iowa" not in body and b"csrf" not in body
        assert [_post(p, f, token)[0] for p, f in forms.items()] == [expected] * 3
    assert _dump() == before


@pytest.mark.parametrize("level", UNITS)
def test_add_saves_each_level_under_its_parent(level: str) -> None:
    u = UNITS[level]
    status, body = _post(NEW, _add(level, "  New   Name "))
    unit = _id(level, "New Name")
    assert status == 201 and f"{u.label} added".encode() in body
    if level == "state":
        assert _col(level, unit, "state_code") == "UT"
    else:
        assert _col(level, unit, u.parent_column) == _id(u.parent_level, u.default)
    assert _td("New Name") in _get(f"/geography?level={level}")[1]
    assert _post(NEW, _add(level, "Poll Added", code="pa"), POLL)[0] == 201


@pytest.mark.parametrize(
    ("level", "change", "message"),
    [
        ("county", {"name": " "}, b"County name is required"),
        ("county", {"name": "x" * 256}, b"must be at most 255 characters"),
        ("county", {"name": "a\x00b"}, b"contains characters that are not allowed"),
        ("county", {"parent_id": "999999"}, b"Select an existing state"),
        ("state", {"code": "1"}, b"Enter a two-letter state code"),
        ("precinct", {"parent_id": "abc"}, b"Select a city"),
    ],
)
def test_invalid_input_is_highlighted_and_nothing_is_saved(level, change, message):
    before = _dump()
    status, body = _post(NEW, {**_add(level, "Valid Name"), **change})
    assert status == 400 and message in body
    assert b'aria-invalid="true"' in body and b"highlighted fields" in body
    assert _dump() == before


@pytest.mark.parametrize("level", UNITS)
def test_duplicates_are_rejected_but_other_parents_are_allowed(level: str) -> None:
    u, before = UNITS[level], _dump()
    status, body = _post(NEW, _add(level, u.existing.upper()))
    assert status == 409 and b'id="name-error">' + u.duplicate in body
    status, body = _post(EDIT, _edit(level, _id(level, u.existing), u.sibling.lower()))
    assert status == 409 and u.duplicate in body
    if level == "state":
        status, body = _post(NEW, {"level": level, "name": "Other", "code": "ia"})
        assert status == 409 and b"A state with this code already exists" in body
    assert _dump() == before
    if level != "state":
        assert _post(NEW, _add(level, u.existing, u.other))[0] == 201


@pytest.mark.parametrize("level", UNITS)
def test_edit_renames_and_reports_no_change(level: str) -> None:
    u = UNITS[level]
    unit = _id(level, u.existing)
    parent = _col(level, unit, u.parent_column) if u.parent_column else None
    status, body = _post(EDIT, _edit(level, unit, "Renamed"))
    assert status == 200 and f"{u.label} Renamed was updated.".encode() in body
    assert _col(level, unit, u.name) == "Renamed"
    assert not u.parent_column or _col(level, unit, u.parent_column) == parent
    assert (
        f"{u.label} not changed".encode()
        in _post(EDIT, _edit(level, unit, " Renamed "))[1]
    )
    assert _post(EDIT, _edit(level, unit, "RENAMED"))[0] == 200
    assert _col(level, unit, u.name) == "RENAMED" and len(_events()) == 2


@pytest.mark.parametrize("level", ["county", "city", "precinct", "constituency"])
def test_a_unit_cannot_be_moved_to_another_parent(level: str) -> None:
    u, before = UNITS[level], _dump()
    fields = _edit(
        level, _id(level, u.existing), "X", parent_id=_id(u.parent_level, u.other)
    )
    status, body = _post(EDIT, fields)
    message = f"A {u.noun} can&#x27;t be moved to a different {u.parent_level}."
    assert status == 400 and message.encode() in body and _dump() == before
    assert (
        _post(EDIT, _edit("state", _id("state", "Iowa"), "Iowa", parent_id="9"))[0]
        == 200
    )


def test_a_precinct_maps_to_a_constituency_in_its_own_city() -> None:
    precinct, p1 = _id("precinct", "Precinct 2"), _id("precinct", "Precinct 1")
    d1, d2 = (_id("constituency", f"District {n}", "Iowa City") for n in (1, 2))
    _, form = _get(f"{EDIT}?level=precinct&unit_id={precinct}")
    assert f'value="{d1}"'.encode() in form and f'value="{d2}"'.encode() in form
    assert str(_id("constituency", "District 1", "Omaha")).encode() not in form
    assert b'<option value="">Not mapped</option>' in form
    for target, shown, count in (
        (d2, "District 2", 1),
        (d1, "District 1", 2),
        ("", "Unassigned", 2),
    ):
        fields = _edit("precinct", precinct, "Precinct 2", constituency_id=str(target))
        assert _post(EDIT, fields)[0] == 200
        assert _col("precinct", precinct, "constituency_id") == (target or None)
        assert _get("/geography?level=precinct")[1].count(_td(shown)) == count
    assert _post(EDIT, _edit("constituency", d1, "Downtown"))[0] == 200
    assert _col("precinct", p1, "constituency_id") == d1
    assert _td("Downtown") in _get("/geography?level=precinct")[1]


def test_a_cross_city_or_unknown_constituency_is_refused() -> None:
    p1, foreign = _id("precinct", "Precinct 1"), _id(
        "constituency", "District 1", "Omaha"
    )
    before = _dump()
    for value, message in (
        (foreign, b"District 1 is in Omaha, but this precinct is in Iowa City."),
        ("999999", b"That constituency no longer exists."),
        ("abc", b"Select a constituency from the list"),
    ):
        status, body = _post(
            EDIT, _edit("precinct", p1, "Precinct 1", constituency_id=value)
        )
        assert status == 400 and message in body
    assert _dump() == before
    with pytest.raises(IntegrityError):
        sql = "UPDATE precinct SET constituency_id = %s WHERE precinct_id = %s"
        DBService.execute(sql, (foreign, p1))


def test_every_problem_is_reported_together() -> None:
    before = _dump()
    status, body = _post(NEW, {"level": "state", "name": "iowa", "code": "9"})
    assert status == 409 and b"Enter a two-letter state code" in body
    assert UNITS["state"].duplicate in body
    fields = _edit(
        "precinct",
        _id("precinct", "Precinct 2"),
        "precinct 1",
        constituency_id=_id("constituency", "District 1", "Omaha"),
        parent_id=_id("city", "Omaha"),
    )
    status, body = _post(EDIT, fields)
    assert status == 409 and UNITS["precinct"].duplicate in body
    assert b"can&#x27;t be moved to a different city" in body
    assert b"District 1 is in Omaha" in body and _dump() == before


@pytest.mark.parametrize("level", UNITS)
def test_an_unused_unit_is_deleted_after_confirmation(level: str) -> None:
    u, unit = UNITS[level], _free(level)
    status, page = _get(f"{DELETE}?level={level}&unit_id={unit}")
    question = f"Are you sure you want to delete {u.label.lower()} {u.free}?"
    assert status == 200 and question.encode() in page and b">Delete</button" in page
    assert _col(level, unit, u.name) == u.free
    status, body = _post(DELETE, _delete(level, unit))
    assert status == 200 and f"{u.label} {u.free} was deleted.".encode() in body
    assert _col(level, unit, u.name) is None and len(_events()) == 1
    assert _td(u.free) not in _get(f"/geography?level={level}")[1]
    assert _get(f"{EDIT}?level={level}&unit_id={unit}")[0] == 404


@pytest.mark.parametrize("level", UNITS)
def test_a_unit_in_use_cannot_be_deleted(level: str) -> None:
    unit, before = _busy(level), _dump()
    status, page = _get(f"{DELETE}?level={level}&unit_id={unit}")
    assert status == 200 and b'id="delete-blocked"' in page and b"is in use by" in page
    assert b"<form" not in page and b">Delete</button" not in page
    status, body = _post(DELETE, _delete(level, unit))
    assert status == 409 and b"can&#x27;t be deleted because it is in use by" in body
    assert _dump() == before


def test_a_state_is_deleted_only_from_the_bottom_up() -> None:
    chain = [
        ("state", _id("state", "Nebraska")),
        ("county", _id("county", "Douglas")),
        ("city", _id("city", "Omaha")),
        ("constituency", _id("constituency", "District 1", "Omaha")),
    ]
    assert [_post(DELETE, _delete(*step))[0] for step in chain[:3]] == [409] * 3
    assert [_post(DELETE, _delete(*step))[0] for step in reversed(chain)] == [200] * 4
    assert _col("state", chain[0][1], "state_name") is None and len(_events()) == 4


def test_renaming_a_unit_in_use_keeps_everything_pointing_at_it() -> None:
    queries = (
        "SELECT county_id, state_id FROM county",
        "SELECT city_id, county_id FROM city",
        "SELECT precinct_id, city_id, constituency_id FROM precinct",
        "SELECT constituency_id, city_id FROM electoral_constituency",
        "SELECT user_id, precinct_id FROM account",
        "SELECT * FROM election_precinct",
        "SELECT user_id, city_id FROM address",
    )
    before = [_rows(f"{q} ORDER BY 1") for q in queries]
    units = [(level, _busy(level)) for level in UNITS]
    for level, unit in units:
        u = UNITS[level]
        assert b"is in use by" in _get(f"{EDIT}?level={level}&unit_id={unit}")[1]
        assert _post(EDIT, _edit(level, unit, f"{u.busy} Renamed"))[0] == 200
        assert _col(level, unit, u.name) == f"{u.busy} Renamed"
    assert [_rows(f"{q} ORDER BY 1") for q in queries] == before


def test_forged_or_missing_form_tokens_are_refused() -> None:
    unit, before = _free("precinct"), _dump()
    forms = {
        NEW: _add("county", "Cedar"),
        EDIT: _edit("precinct", unit, "Hacked"),
        DELETE: _delete("precinct", unit),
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
    admin, poll = _user("geo-admin@example.com"), _user("geo-poll@example.com")
    iowa = _id("state", "Iowa")
    assert _post(NEW, _add("county", "Cedar"))[0] == 201
    cedar = _id("county", "Cedar")
    assert _post(EDIT, _edit("county", cedar, "Cedar Valley"), POLL)[0] == 200
    assert _post(NEW, _add("constituency", "District 9"))[0] == 201
    assert _post(DELETE, _delete("county", cedar))[0] == 200
    created, updated, other, deleted = _events()
    assert [e["action"] for e in (created, updated, other, deleted)] == [
        "geography_created",
        "geography_updated",
        "geography_created",
        "geography_deleted",
    ]
    assert [e["actor_user_id"] for e in (created, updated, other, deleted)] == [
        admin,
        poll,
        admin,
        admin,
    ]
    assert other["table_name"] == "electoral_constituency"
    assert {e["table_name"] for e in (created, updated, deleted)} == {"county"}
    assert created["row_id"] == updated["row_id"] == deleted["row_id"] == cedar
    assert created["redacted_change_summary"] == f"state_id={iowa}; name=Cedar"
    assert updated["redacted_change_summary"] == "name: Cedar -> Cedar Valley"
    assert deleted["redacted_change_summary"] == f"state_id={iowa}; name=Cedar Valley"
    assert all(0 <= e["age"] <= 60 for e in _events())
    _post(NEW, _add("county", "johnson"))
    _post(DELETE, _delete("state", iowa))
    assert len(_events()) == 4
    before = _dump()
    with mock.patch.object(GeographyAuditData, "record", side_effect=RuntimeError("x")):
        assert _post(NEW, _add("county", "Linn Two"))[0] == 503
        assert (
            _post(EDIT, _edit("county", _id("county", "Johnson"), "Johnston"))[0] == 503
        )
        assert _post(DELETE, _delete("precinct", _free("precinct")))[0] == 503
    assert _dump() == before


def test_sql_and_html_are_treated_as_plain_text() -> None:
    sql, html = "x'); DROP TABLE county;--", "<script>alert(1)</script>"
    assert _post(NEW, _add("county", sql))[0] == 201
    assert _col("county", _id("county", sql), "county_name") == sql
    status, result = _post(NEW, _add("county", html))
    unit = _id("county", html)
    pages = [result, _get("/geography?level=county")[1]]
    pages += [_get(f"{p}?level=county&unit_id={unit}")[1] for p in (EDIT, DELETE)]
    assert status == 201 and all(html.encode() not in p for p in pages)
    assert all(b"&lt;script&gt;" in page for page in pages)
    before = _dump()
    for bad in ("1 OR 1=1", "1; DROP TABLE state", "%27"):
        assert _get(f"/geography?level=county&state_id={bad}")[0] == 400
        assert _get(f"{EDIT}?level=county&unit_id={bad}")[0] == 400
        assert (
            _post(NEW, {"level": "county", "name": "Cedar", "parent_id": bad})[0] == 400
        )
        assert _post(DELETE, {"level": "county", "unit_id": bad})[0] == 400
    assert _dump() == before


def test_failures_show_a_friendly_error_and_save_nothing(caplog) -> None:
    johnson, spare = _id("county", "Johnson"), _free("county")
    before, down = _dump(), RuntimeError("database down")
    calls = (
        ("create_county", NEW, _add("county", "secret-name-123"), b"save this county"),
        (
            "update_county",
            EDIT,
            _edit("county", johnson, "Johnston"),
            b"save this county",
        ),
        ("delete_unit", DELETE, _delete("county", spare), b"delete this county"),
    )
    for function, path, fields, message in calls:
        with mock.patch.object(geographyService, function, side_effect=down):
            status, body = _post(path, fields)
        assert status == 503 and b"Unable to " + message in body
        assert b"database down" not in body
    with mock.patch.object(geographyService, "list_states", side_effect=down):
        status, body = _get("/geography?level=state")
    assert status == 503 and b"Unable to load state records." in body
    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(errors) == 4 and all(r.exc_info for r in errors)
    assert "secret-name-123" not in caplog.text and _dump() == before


def test_each_operation_finishes_within_three_seconds() -> None:
    unit = _free("county")
    steps = (
        lambda: _get("/geography?level=county"),
        lambda: _post(NEW, _add("county", "Cedar")),
        lambda: _post(EDIT, _edit("county", unit, "Renamed")),
        lambda: _post(DELETE, _delete("county", unit)),
    )
    for step in steps:
        started = time.perf_counter()
        assert step()[0] in (200, 201)
        assert time.perf_counter() - started < 3.0
