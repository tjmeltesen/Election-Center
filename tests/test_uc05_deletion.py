"""UC05 behavioral contracts using shared SQLAlchemy fixtures."""

from datetime import datetime, timezone
from unittest import mock
import time

import pytest

from controllers.geography_edit_views import LEVEL_PLURALS
from models.auditing import geo_audit
from services.internal import geographyService
from services.security.hashing import generate_csrf_token
from support.http import page_data, simulate_request
from support.uc05 import (
    _add,
    _busy,
    _col,
    _delete,
    _dump,
    _edit,
    _events,
    _free,
    _get,
    _id,
    _post,
    _relationships,
    _user,
    ADMIN,
    DELETE,
    EDIT,
    geography_data,
    NEW,
    POLL,
    UNITS,
)


@pytest.mark.parametrize("level", UNITS)
def test_an_unused_unit_is_deleted_after_confirmation(level: str) -> None:
    u, unit = UNITS[level], _free(level)
    status, page = _get(f"{DELETE}?level={level}&unit_id={unit}")
    assert status == 200
    data = page_data(page)
    assert (data["level"], data["unit_id"], data["name"]) == (level, unit, u.free)
    assert not data["blocked"]
    assert data["csrf_token"]
    assert _col(level, unit, u.name) == u.free
    status, body = _post(DELETE, _delete(level, unit))
    assert status == 200
    data = page_data(body)
    assert (data["outcome"], data["name"]) == ("deleted", u.free)
    assert _col(level, unit, u.name) is None and len(_events()) == 1
    _, listing = _get(f"/geography?level={level}")
    assert unit not in {row[u.id] for row in page_data(listing)[LEVEL_PLURALS[level]]}
    assert _get(f"{EDIT}?level={level}&unit_id={unit}")[0] == 404


@pytest.mark.parametrize("level", UNITS)
def test_a_unit_in_use_cannot_be_deleted(level: str) -> None:
    unit, before = _busy(level), _dump()
    status, page = _get(f"{DELETE}?level={level}&unit_id={unit}")
    assert status == 200 and "is in use by" in page_data(page)["blocked"]
    status, body = _post(DELETE, _delete(level, unit))
    assert status == 409
    assert "can't be deleted because it is in use by" in page_data(body)["blocked"]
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
    before = _relationships()
    units = [(level, _busy(level)) for level in UNITS]
    for level, unit in units:
        u = UNITS[level]
        assert b"is in use by" in _get(f"{EDIT}?level={level}&unit_id={unit}")[1]
        assert _post(EDIT, _edit(level, unit, f"{u.busy} Renamed"))[0] == 200
        assert _col(level, unit, u.name) == f"{u.busy} Renamed"
    assert _relationships() == before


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
    admin = _user("geo-admin@example.com")
    iowa = _id("state", "Iowa")
    assert _post(NEW, _add("county", "Cedar"))[0] == 201
    cedar = _id("county", "Cedar")
    assert _post(EDIT, _edit("county", cedar, "Cedar Valley"))[0] == 200
    assert _post(NEW, _add("constituency", "District 9"))[0] == 201
    assert _post(DELETE, _delete("county", cedar))[0] == 200
    created, updated, other, deleted = _events()
    assert [e.action for e in (created, updated, other, deleted)] == [
        "geography_created",
        "geography_updated",
        "geography_created",
        "geography_deleted",
    ]
    assert [e.actor_user_id for e in (created, updated, other, deleted)] == [
        admin,
        admin,
        admin,
        admin,
    ]
    assert other.table_name == "electoral_constituency"
    assert {e.table_name for e in (created, updated, deleted)} == {"county"}
    assert created.row_id == updated.row_id == deleted.row_id == cedar
    assert created.redacted_change_summary == f"state_id={iowa}; name=Cedar"
    assert updated.redacted_change_summary == "name: Cedar -> Cedar Valley"
    assert deleted.redacted_change_summary == f"state_id={iowa}; name=Cedar Valley"
    assert all(
        0
        <= (
            datetime.now(timezone.utc).replace(tzinfo=None) - e.occurred_at
        ).total_seconds()
        <= 60
        for e in _events()
    )
    _post(NEW, _add("county", "johnson"))
    _post(DELETE, _delete("state", iowa))
    assert len(_events()) == 4
    before = _dump()
    with mock.patch.object(
        geo_audit, "record_geography", side_effect=RuntimeError("x")
    ):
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
    assert _col("county", unit, "county_name") == html
    assert all(html in str(page_data(page)) for page in pages)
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
