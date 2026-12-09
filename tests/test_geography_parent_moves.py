from unittest.mock import patch

import pytest
from sqlalchemy import inspect
from sqlmodel import select, update

from db.initdb import ConstituencyMigrationError, upgrade_schema
from controllers.geography_edit_views import LEVEL_PLURALS
from models.dbservice import DBService
from models.elections.election import Election
from models.elections.race import Race
from models.geographic import GEOGRAPHY_MODELS, GeographyValidationError, Precinct
from models.precincts.coverage import ZipCoverage
from models.precincts.profile import PrecinctProfile
from models.users.account import Account
from services.security.hashing import generate_csrf_token
from support.http import page_data, simulate_request
from support.uc05 import (
    ADMIN,
    DENIED,
    EDIT,
    NEW,
    UNITS,
    _col,
    _dump,
    _edit,
    _events,
    _get,
    _id,
    _post,
    _user,
    geography_data,
)

__all__ = ["geography_data"]

MOVES = [
    ("county", "Tempshire", "Nebraska"),
    ("city", "Cedar Rapids", "Johnson"),
    ("constituency", "District 2", "Coralville"),
    ("precinct", "Precinct 2", "Coralville"),
]


@pytest.mark.parametrize(("level", "name", "target"), MOVES)
def test_inline_parent_move_saves_both_fields_and_audits_once(
    level: str, name: str, target: str
) -> None:
    unit = UNITS[level]
    identifier = _id(level, name)
    old_parent = _col(level, identifier, unit.parent_column)
    parent = _id(unit.parent_level, target)
    form = _edit(level, identifier, "  Renamed   unit  ", parent_id=parent)
    form["csrf_token"] = generate_csrf_token(ADMIN, EDIT)
    status, _, body = simulate_request(
        "POST",
        EDIT,
        form,
        f"session_token={ADMIN}",
        accept="application/json",
    )
    assert status == 200, body
    assert page_data(body)["name"] == "Renamed unit"
    assert _col(level, identifier, unit.name) == "Renamed unit"
    assert _col(level, identifier, unit.parent_column) == parent
    assert len(_events()) == 1
    summary = _events()[0].redacted_change_summary
    assert summary is not None
    assert f"{unit.parent_level}: {old_parent} -> {parent}" in summary
    assert _post(EDIT, form)[0] == 200
    assert len(_events()) == 1
    for selected, present in ((old_parent, False), (parent, True)):
        _, listing = _get(f"/geography?level={level}&{unit.parent_column}={selected}")
        data = page_data(listing)
        records = data[LEVEL_PLURALS[level]]
        assert any(record[unit.id] == identifier for record in records) is present
        assert data["edit_csrf_token"]


@pytest.mark.parametrize(("level", "name", "target"), MOVES)
def test_parent_move_checks_duplicates_in_the_destination(
    level: str, name: str, target: str
) -> None:
    unit = UNITS[level]
    identifier = _id(level, name)
    parent = _id(unit.parent_level, target)
    assert _post(NEW, {"level": level, "name": name, "parent_id": parent})[0] == 201
    before = _dump()
    status, body = _post(EDIT, _edit(level, identifier, name, parent_id=parent))
    assert status == 409
    assert "already exists" in page_data(body)["errors"]["name"]
    assert _dump() == before


@pytest.mark.parametrize(("level", "name", "target"), MOVES)
@pytest.mark.parametrize("parent", ["0", "999999"])
def test_parent_move_rejects_invalid_or_missing_parents(
    level: str, name: str, target: str, parent: str
) -> None:
    before = _dump()
    status, body = _post(
        EDIT, _edit(level, _id(level, name), "Changed", parent_id=parent)
    )
    assert status == 400
    assert "parent_id" in page_data(body)["errors"]
    assert _dump() == before


@pytest.mark.parametrize(("level", "name", "target"), MOVES)
def test_a_failed_audit_rolls_back_the_parent_and_name(
    level: str, name: str, target: str
) -> None:
    unit = UNITS[level]
    record = GEOGRAPHY_MODELS[level].get_by_id(_id(level, name))
    assert record is not None
    before = _dump()
    values = {unit.name: "Changed", unit.parent_column: _id(unit.parent_level, target)}
    with (
        patch.object(type(record), "audit", side_effect=RuntimeError("audit failed")),
        pytest.raises(RuntimeError, match="audit failed"),
    ):
        record.update(actor_user_id=_user("geo-admin@example.com"), **values)
    assert _dump() == before
    assert getattr(record, unit.name) == name


@pytest.mark.parametrize("level", ["county", "city", "constituency", "precinct"])
def test_model_callers_cannot_bypass_the_unused_only_rule(level: str) -> None:
    unit = UNITS[level]
    record = GEOGRAPHY_MODELS[level].get_by_id(
        _id(level, unit.busy, unit.default or None)
    )
    assert record is not None
    before = _dump()
    with pytest.raises(GeographyValidationError) as caught:
        record.update(
            actor_user_id=_user("geo-admin@example.com"),
            **{unit.parent_column: _id(unit.parent_level, unit.other)},
        )
    assert caught.value.status == 409
    assert "in use" in caught.value.errors["parent_id"]
    assert _dump() == before


@pytest.mark.parametrize("dependency", ["race", "profile", "coverage", "mapping"])
def test_parent_moves_check_dependencies_beyond_the_old_delete_counts(
    dependency: str,
) -> None:
    level = "constituency" if dependency in {"race", "mapping"} else "precinct"
    name = "District 2" if level == "constituency" else "Precinct 2"
    identifier = _id(level, name)
    with DBService.transaction() as session:
        if dependency == "race":
            election = session.exec(select(Election)).first()
            assert election is not None
            session.add(
                Race(
                    election_id=election.election_id,
                    name="Council",
                    constituency_id=identifier,
                )
            )
        elif dependency == "profile":
            session.add(
                PrecinctProfile(
                    precinct_id=identifier,
                    polling_location="Hall",
                    office_name="Office",
                    office_phone="555-123-4567",
                    office_email="office@example.test",
                    office_mailing_address="1 Main St",
                )
            )
        elif dependency == "coverage":
            session.add(
                ZipCoverage(precinct_id=identifier, zip_code="52240", zip_plus4="0001")
            )
        else:
            session.exec(
                update(Precinct)
                .where(Precinct.precinct_id == _id("precinct", "Precinct 2"))
                .values(constituency_id=identifier)
            )
    before = _dump()
    status, body = _post(
        EDIT,
        _edit(level, identifier, name, parent_id=_id("city", "Coralville")),
    )
    assert status == 409, body
    assert "in use" in page_data(body)["errors"]["parent_id"]
    assert _dump() == before


def test_precinct_parent_move_does_not_silently_drop_a_constituency_mapping() -> None:
    precinct = _id("precinct", "Precinct 2")
    assert (
        _post(
            EDIT,
            _edit(
                "precinct",
                precinct,
                "Precinct 2",
                constituency_id=_id("constituency", "District 2"),
            ),
        )[0]
        == 200
    )
    before = _dump()
    status, body = _post(
        EDIT,
        _edit(
            "precinct",
            precinct,
            "Precinct 2",
            parent_id=_id("city", "Coralville"),
        ),
    )
    assert status == 400
    assert "own city" in page_data(body)["errors"]["constituency_id"]
    assert _dump() == before


def test_parent_moves_require_the_existing_role_and_csrf_checks() -> None:
    fields = _edit(
        "county",
        _id("county", "Tempshire"),
        "Tempshire",
        parent_id=_id("state", "Nebraska"),
    )
    before = _dump()
    for token, status in DENIED:
        assert _post(EDIT, fields, token)[0] == status
    assert _post(EDIT, fields, csrf="forged")[0] == 403
    assert _dump() == before


@pytest.mark.parametrize(
    ("level", "expected"),
    [
        ("state", {"counties": {"1": 3, "2": 1}}),
        ("county", {"cities": {"1": 2, "2": 1, "3": 1}}),
        (
            "city",
            {
                "precincts": {"1": 2, "2": 1},
                "constituencies": {"1": 2, "4": 1},
            },
        ),
        ("constituency", {"precincts": {"1": 2}}),
        ("precinct", {"voters": {"1": 1}, "constituencies": {"1": 1, "2": 1}}),
    ],
)
def test_assignment_counts_cover_each_tab_without_counting_staff(
    level: str, expected: dict[str, dict[str, int]]
) -> None:
    manager = _user("geo-poll@example.com")
    with DBService.transaction() as session:
        session.exec(
            update(Precinct).where(Precinct.precinct_id == 2).values(constituency_id=1)
        )
        session.exec(
            update(Account).where(Account.user_id == manager).values(precinct_id=1)
        )
    status, body = _get(f"/geography?level={level}")
    assert status == 200
    assert page_data(body)["assignment_counts"] == expected


def test_assignment_counts_follow_saved_parent_changes() -> None:
    assert page_data(_get("/geography?level=state")[1])["assignment_counts"] == {
        "counties": {"1": 3, "2": 1}
    }
    assert (
        _post(
            EDIT,
            _edit("county", _id("county", "Tempshire"), "Tempshire", parent_id="2"),
        )[0]
        == 200
    )
    assert page_data(_get("/geography?level=state")[1])["assignment_counts"] == {
        "counties": {"1": 2, "2": 2}
    }


@pytest.mark.parametrize(
    ("current", "links", "conflict"),
    [
        (1, [], False),
        (None, [], False),
        (None, [1, 1], False),
        (1, [1], False),
        (None, [1, 2], True),
        (1, [2], True),
        (None, [3], True),
    ],
)
def test_upgrade_preserves_single_assignments_and_refuses_ambiguous_elected_body_links(
    current: int | None, links: list[int], conflict: bool
) -> None:
    with (
        DBService.engine()
        .connect()
        .execution_options(isolation_level="AUTOCOMMIT") as connection
    ):
        connection.exec_driver_sql(
            "CREATE TABLE precinct_constituency (precinct_id INT NOT NULL, "
            "elected_body VARCHAR(100) NOT NULL, constituency_id INT NOT NULL, "
            "PRIMARY KEY (precinct_id, elected_body))"
        )
        try:
            connection.exec_driver_sql(
                "UPDATE precinct SET constituency_id = %s WHERE precinct_id = 1",
                (current,),
            )
            for index, constituency in enumerate(links):
                connection.exec_driver_sql(
                    "INSERT INTO precinct_constituency VALUES (1, %s, %s)",
                    (f"Body {index}", constituency),
                )
            if conflict:
                with pytest.raises(
                    ConstituencyMigrationError,
                    match="conflicting constituency assignments",
                ):
                    upgrade_schema(connection)
                assert inspect(connection).has_table("precinct_constituency")
                assert connection.exec_driver_sql(
                    "SELECT COUNT(*) FROM precinct_constituency"
                ).scalar_one() == len(links)
                expected = current
            else:
                upgrade_schema(connection)
                assert not inspect(connection).has_table("precinct_constituency")
                upgrade_schema(connection)
                expected = 1 if links else current
            assert (
                connection.exec_driver_sql(
                    "SELECT constituency_id FROM precinct WHERE precinct_id = 1"
                ).scalar_one()
                == expected
            )
        finally:
            connection.exec_driver_sql("DROP TABLE IF EXISTS precinct_constituency")
