"""UC05 behavioral contracts using shared SQLAlchemy fixtures."""

from sqlalchemy.exc import IntegrityError
from sqlmodel import select, update
import pytest

from controllers.geography_edit_views import LEVEL_PLURALS
from models.dbservice import DBService
from models.geographic import Precinct
from support.http import page_data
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
    DELETE,
    DENIED,
    EDIT,
    geography_data,
    GEOGRAPHY_MODELS,
    NEW,
    UNITS,
)


def test_administrator_opens_each_level_and_sees_its_units() -> None:
    for level, plural in LEVEL_PLURALS.items():
        name_field = UNITS[level].name
        column = getattr(GEOGRAPHY_MODELS[level], name_field)
        names = DBService.execute(select(column).order_by(column)).all()
        status, body = _get(f"/geography?level={level}")
        assert status == 200
        data = page_data(body)
        assert data["level"] == level
        assert [record[name_field] for record in data[plural]] == list(names)


def test_lists_filter_by_parent_and_reject_bad_filters() -> None:
    status, body = _get("/geography")
    assert status == 200 and page_data(body)["level"] == "state"
    for level, parent_level, parent, expected in (
        ("county", "state", "Iowa", {"Johnson", "Linn", "Tempshire"}),
        ("city", "county", "Johnson", {"Iowa City", "Coralville"}),
        ("precinct", "city", "Iowa City", {"Precinct 1", "Precinct 2"}),
        ("constituency", "city", "Iowa City", {"District 1", "District 2"}),
    ):
        parent_id = _id(parent_level, parent)
        status, body = _get(f"/geography?level={level}&{parent_level}_id={parent_id}")
        assert status == 200
        data = page_data(body)
        assert data[f"{parent_level}_id"] == str(parent_id)
        assert {
            row[UNITS[level].name] for row in data[LEVEL_PLURALS[level]]
        } == expected
    city = _id("city", "Iowa City")
    status, body = _get(f"{NEW}?level=precinct&parent_id={city}")
    assert status == 200 and page_data(body)["data"]["parent_id"] == str(city)
    for bad in ("abc", "0", "-1", "1 OR 1=1"):
        status, body = _get(f"/geography?level=county&state_id={bad}")
        assert status == 400 and not page_data(body).get("counties")


def test_geography_reads_and_writes_require_an_administrator() -> None:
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
            assert status == expected
            assert "Iowa" not in str(page_data(body))
            assert not page_data(body).get("csrf_token")
        assert [_post(p, f, token)[0] for p, f in forms.items()] == [expected] * 3
    assert _dump() == before


@pytest.mark.parametrize("level", UNITS)
def test_add_saves_each_level_under_its_parent(level: str) -> None:
    u = UNITS[level]
    status, body = _post(NEW, _add(level, "  New   Name "))
    unit = _id(level, "New Name")
    assert status == 201
    data = page_data(body)
    assert (data["level"], data["outcome"], data["name"]) == (
        level,
        "added",
        "New Name",
    )
    if level == "state":
        assert _col(level, unit, "state_code") == "UT"
    else:
        assert _col(level, unit, u.parent_column) == _id(u.parent_level, u.default)
    _, listing = _get(f"/geography?level={level}")
    assert "New Name" in [
        row[u.name] for row in page_data(listing)[LEVEL_PLURALS[level]]
    ]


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
    assert status == 400
    assert any(
        message.decode() in error for error in page_data(body)["errors"].values()
    )
    assert _dump() == before


@pytest.mark.parametrize("level", UNITS)
def test_duplicates_are_rejected_but_other_parents_are_allowed(level: str) -> None:
    u, before = UNITS[level], _dump()
    status, body = _post(NEW, _add(level, u.existing.upper()))
    assert status == 409 and u.duplicate.decode() in page_data(body)["errors"]["name"]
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
    assert status == 200
    data = page_data(body)
    assert (data["outcome"], data["name"]) == ("updated", "Renamed")
    assert _col(level, unit, u.name) == "Renamed"
    assert not u.parent_column or _col(level, unit, u.parent_column) == parent
    status, body = _post(EDIT, _edit(level, unit, " Renamed "))
    assert status == 200 and page_data(body)["outcome"] == "unchanged"
    assert _post(EDIT, _edit(level, unit, "RENAMED"))[0] == 200
    assert _col(level, unit, u.name) == "RENAMED" and len(_events()) == 2


@pytest.mark.parametrize("level", ["county", "city", "precinct", "constituency"])
def test_an_in_use_unit_cannot_be_moved_to_another_parent(level: str) -> None:
    u, before = UNITS[level], _dump()
    fields = _edit(
        level,
        _id(level, u.busy, u.default or None),
        "X",
        parent_id=_id(u.parent_level, u.other),
    )
    if level == "precinct":
        fields["constituency_id"] = ""
    status, body = _post(EDIT, fields)
    assert status == 409
    assert "in use" in page_data(body)["errors"]["parent_id"]
    assert _dump() == before
    assert (
        _post(EDIT, _edit("state", _id("state", "Iowa"), "Iowa", parent_id="9"))[0]
        == 200
    )


def test_a_precinct_maps_to_a_constituency_in_its_own_city() -> None:
    precinct, p1 = _id("precinct", "Precinct 2"), _id("precinct", "Precinct 1")
    d1, d2 = (_id("constituency", f"District {n}", "Iowa City") for n in (1, 2))
    _, form = _get(f"{EDIT}?level=precinct&unit_id={precinct}")
    assert {choice[0] for choice in page_data(form)["mapping_choices"]} == {d1, d2}
    for target in (d2, d1, ""):
        fields = _edit("precinct", precinct, "Precinct 2", constituency_id=str(target))
        assert _post(EDIT, fields)[0] == 200
        assert _col("precinct", precinct, "constituency_id") == (target or None)
        _, listing = _get("/geography?level=precinct")
        data = page_data(listing)
        row = next(row for row in data["precincts"] if row["precinct_id"] == precinct)
        assert row["constituency_id"] == (target or None)
    assert _post(EDIT, _edit("constituency", d1, "Downtown"))[0] == 200
    assert _col("precinct", p1, "constituency_id") == d1
    _, listing = _get("/geography?level=precinct")
    assert any(
        row["constituency_id"] == d1 and row["constituency_name"] == "Downtown"
        for row in page_data(listing)["constituency_choices"]
    )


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
        "precinct 3",
        constituency_id=_id("constituency", "District 1", "Omaha"),
        parent_id=_id("city", "Coralville"),
    )
    status, body = _post(EDIT, fields)
    assert status == 409 and UNITS["precinct"].duplicate in body
    assert b"District 1 is in Omaha" in body and _dump() == before
