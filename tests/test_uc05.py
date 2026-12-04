"""UC05 behavioral contracts using shared SQLAlchemy fixtures."""

from sqlalchemy.exc import IntegrityError
from sqlmodel import select, update
import pytest

from controllers.geography_edit_views import LEVEL_PLURALS
from models.dbservice import DBService
from models.geographic import Precinct
from support.uc05 import (
    _add,
    _col,
    _delete,
    _dump,
    _edit,
    _events,
    _get,
    _id,
    _post,
    _td,
    ADMIN,
    DELETE,
    DENIED,
    EDIT,
    geography_data,
    GEOGRAPHY_MODELS,
    NEW,
    POLL,
    UNITS,
)


@pytest.mark.parametrize("token", [ADMIN, POLL])
def test_staff_open_each_level_and_see_its_units(token: str) -> None:
    assert b"Electoral geography" in _get("/geography", token)[1]
    for level, plural in LEVEL_PLURALS.items():
        column = getattr(GEOGRAPHY_MODELS[level], UNITS[level].name)
        names = DBService.execute(select(column).order_by(column)).all()
        status, body = _get(f"/geography?level={level}", token)
        assert (
            status == 200
            and f'id="level-heading">{plural.capitalize()}<'.encode() in body
        )
        assert all(_td(n) in body for n in names)
        assert body.index(_td(names[0])) < body.index(_td(names[-1]))
        assert f'href="/geography/new?level={level}"'.encode() in body
        assert body.count(f"edit?level={level}&amp;unit_id=".encode()) == len(names)


def test_lists_filter_by_parent_and_reject_bad_filters() -> None:
    state = _id("state", "Iowa")
    county = _id("county", "Johnson")
    city = _id("city", "Iowa City")
    _, body = _get("/geography")
    assert b'id="level-heading">States<' in body
    assert f'href="/geography?level=county&amp;state_id={state}"'.encode() in body
    _, body = _get(f"/geography?level=county&state_id={state}")
    assert _td("Johnson") in body and _td("Linn") in body and _td("Douglas") not in body
    assert f'href="/geography?level=city&amp;county_id={county}"'.encode() in body
    _, body = _get(f"/geography?level=city&county_id={county}")
    assert _td("Iowa City") in body and _td("Omaha") not in body
    assert f'href="/geography?level=precinct&amp;city_id={city}"'.encode() in body
    assert f'href="/geography?level=constituency&amp;city_id={city}"'.encode() in body
    _, body = _get(f"/geography?level=precinct&city_id={city}")
    assert _td("Precinct 2") in body and _td("Precinct 3") not in body
    assert b'aria-label="Selected geography"' in body
    assert f'href="/geography?level=constituency&amp;city_id={city}"'.encode() in body
    assert f'href="{NEW}?level=precinct&amp;parent_id={city}"'.encode() in body
    _, body = _get(f"{NEW}?level=precinct&parent_id={city}")
    assert f'<option value="{city}" selected>'.encode() in body
    assert f'href="/geography?level=precinct&amp;city_id={city}"'.encode() in body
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
    foreign = _id("constituency", "District 1", "Omaha")
    assert f'<option value="{foreign}"'.encode() not in form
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
        DBService.execute(
            update(Precinct)
            .where(Precinct.precinct_id == p1)
            .values(constituency_id=foreign)
        )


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
