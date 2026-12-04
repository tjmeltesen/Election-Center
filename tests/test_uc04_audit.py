"""UC04 behavioral contracts using shared SQLAlchemy fixtures."""

from datetime import datetime, timedelta, timezone
from html import unescape
from unittest import mock
import json

from sqlalchemy import Table
from sqlalchemy.sql.visitors import iterate
from sqlmodel import SQLModel
import pytest

from models.auditing import search_audit
from models.auditing.audit import Audit
from models.dbservice import DBService
from models.voter_search import search_voters, SORT_COLUMNS, VoterSearchCriteria
from services.internal import voterSearchService
from support.http import simulate_request
from support.uc04 import (
    _audit,
    _fresh_start,
    _id,
    _page,
    _profile,
    _search_indexes,
    ADMIN_TOKEN,
    POLL_TOKEN,
    TODAY,
    TOTAL_VOTERS,
    voter_data,
)


def test_a_search_is_recorded_with_actor_criteria_count_and_time() -> None:
    before = _fresh_start()
    iowa = str(_id("state", "code", "IA"))
    status, _ = _page({"name": "anderson", "state_id": iowa, "zip": "52240"})
    assert status == 200
    rows = _audit()
    assert len(rows) == before + 1
    row = rows[-1]
    assert row.actor_user_id == _id("voter", "name", "Anderson Admin")
    assert row.affected_user_id is None
    assert row.action == "voter_search"
    assert row.result_count == 2
    assert json.loads(row.redacted_change_summary) == {
        "name": "anderson",
        "state_id": iowa,
        "zip": "52240",
    }
    assert (
        0
        <= (
            datetime.now(timezone.utc).replace(tzinfo=None) - row.occurred_at
        ).total_seconds()
        < 60
    )  # stored in UTC


def test_poll_manager_searches_are_recorded_too() -> None:
    before = _fresh_start(POLL_TOKEN)
    _page({"status": "Pending"}, POLL_TOKEN)
    rows = _audit(POLL_TOKEN)
    assert len(rows) == before + 1
    assert (rows[-1].result_count, rows[-1].redacted_change_summary) == (
        2,
        '{"status":"Pending"}',
    )


def test_paging_and_sorting_are_not_new_searches() -> None:
    before = _fresh_start()
    _page({"status": "Approved"})
    _page({"status": "Approved", "page": "2"})
    _page({"status": "Approved", "sort": "zip", "dir": "desc"})
    _page({"status": "Approved", "sort": "zip", "dir": "desc", "page": "2"})
    assert len(_audit()) == before + 1


def test_returning_from_a_profile_is_not_a_new_search() -> None:
    before = _fresh_start()
    _, body = _page({"name": "alice"})
    profile = unescape(
        body.split('aria-label="View profile of voter', 1)[0]
        .rsplit('href="', 1)[1]
        .split('"', 1)[0]
    )
    _, _, profile_body = simulate_request(
        "GET", profile, cookie=f"session_token={ADMIN_TOKEN}"
    )
    back = unescape(
        profile_body.decode()
        .split('id="back-to-results" href="', 1)[1]
        .split('"', 1)[0]
    )
    status, _, _ = simulate_request("GET", back, cookie=f"session_token={ADMIN_TOKEN}")
    assert status == 200
    assert len(_audit()) == before + 1


def test_changing_criteria_is_a_new_search() -> None:
    """Including removing one filter chip (UC04-FR10)."""
    before = _fresh_start()
    _page({"name": "anderson", "zip": "52240"})
    _page({"zip": "52240"})
    _page({"zip": "52240", "status": "Approved"})
    rows = _audit()
    assert len(rows) == before + 3
    assert [r.result_count for r in rows[-3:]] == [2, 2, 1]


def test_rerunning_an_earlier_search_after_another_is_recorded() -> None:
    before = _fresh_start()
    _page({"name": "dan"})
    _page({"name": "erin"})
    _page({"name": "dan"})
    assert len(_audit()) == before + 3


def test_same_search_after_the_window_is_recorded_again() -> None:
    before = _fresh_start(POLL_TOKEN)
    poll = _id("voter", "name", "Pat Anderson")
    DBService.execute(
        Audit(
            actor_user_id=poll,
            action="voter_search",
            result_count=1,
            occurred_at=datetime.now(timezone.utc).replace(tzinfo=None)
            - timedelta(minutes=search_audit.SEARCH_REPEAT_WINDOW_MINUTES + 1),
            redacted_change_summary='{"name":"bob"}',
        )
    )
    _page({"name": "bob"}, POLL_TOKEN)
    assert len(_audit(POLL_TOKEN)) == before + 2


def test_each_user_has_their_own_history() -> None:
    _fresh_start()
    poll_before = _fresh_start(POLL_TOKEN)
    _page({"name": "grace"})
    _page({"name": "grace"}, POLL_TOKEN)
    assert len(_audit(POLL_TOKEN)) == poll_before + 1


def test_unfiltered_and_empty_searches_are_recorded() -> None:
    before = _fresh_start()
    _page()
    _page({"name": "zzz-nobody"})
    rows = _audit()
    assert len(rows) == before + 2
    assert (rows[-2].redacted_change_summary, rows[-2].result_count) == (
        "{}",
        TOTAL_VOTERS,
    )
    assert rows[-1].result_count == 0


def test_invalid_searches_are_not_recorded() -> None:
    before = _fresh_start()
    status, _ = _page({"zip": "1"})
    assert status == 400
    assert len(_audit()) == before


def test_opening_a_profile_is_not_recorded_as_a_search() -> None:
    before = _fresh_start()
    _profile(_id("voter", "name", "Alice Anderson"))
    assert len(_audit()) == before


def test_no_results_are_shown_if_the_search_cannot_be_recorded() -> None:
    _fresh_start()
    with mock.patch.object(
        voterSearchService, "record_search", side_effect=RuntimeError("audit down")
    ):
        status, body = _page({"name": "alice"})
    assert status == 503
    assert "Alice Anderson" not in body.split('id="voter-results"', 1)[1]


def test_record_search_rejects_bad_values() -> None:
    with pytest.raises(ValueError):
        search_audit.record_search(0, "{}", 1)
    with pytest.raises(ValueError):
        search_audit.record_search(1, "{}", -1)


def test_summary_is_stable_and_excludes_page_and_sort() -> None:
    a = search_audit.criteria_summary({"zip": "52240", "name": "x"})
    b = search_audit.criteria_summary({"name": "x", "zip": "52240"})
    assert a == b == '{"name":"x","zip":"52240"}'


def test_schema_creates_the_search_indexes() -> None:
    expected = {
        ("account", "ix_account_role_status"),
        ("address", "ix_address_zip"),
        ("user_record", "ix_user_record_dob"),
    }
    assert expected <= _search_indexes()


def test_metadata_creation_preserves_existing_schema_indexes() -> None:
    before = _search_indexes()
    for _ in range(2):
        SQLModel.metadata.create_all(DBService.engine())
    assert _search_indexes() == before


@pytest.mark.parametrize(
    "criteria, expected",
    [
        (VoterSearchCriteria(name="x"), {"account", "role", "user_record"}),
        (
            VoterSearchCriteria(state_id=1, zip="52240"),
            {"account", "role", "user_record", "county", "city", "address"},
        ),
    ],
)
def test_count_queries_only_join_needed_tables(criteria, expected) -> None:
    with mock.patch.object(DBService, "execute", wraps=DBService.execute) as execute:
        search_voters(criteria, today=TODAY)
    count_statement = execute.call_args_list[0].args[0]
    tables = {
        element.name
        for source in count_statement.get_final_froms()
        for element in iterate(source)
        if isinstance(element, Table)
    }
    assert tables == expected


@pytest.mark.parametrize("sort", ["zip", "precinct"])
@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_nullable_sort_values_are_last(sort: str, direction: str) -> None:
    first = search_voters(
        VoterSearchCriteria(), sort=sort, direction=direction, today=TODAY
    )
    last = search_voters(
        VoterSearchCriteria(),
        sort=sort,
        direction=direction,
        page=first.pages,
        today=TODAY,
    )
    assert last.voters[-1].name == "Jack Nobody"
    assert getattr(last.voters[-1], sort) is None


def test_every_filter_and_sort_together_still_runs() -> None:
    criteria = VoterSearchCriteria(
        name="a",
        min_age=0,
        max_age=130,
        state_id=_id("state", "code", "IA"),
        county_id=_id("county", "name", "Johnson"),
        city_id=_id("city", "name", "Iowa City"),
        zip="52240",
        precinct_id=_id("precinct", "name", "IC-1"),
        status="Approved",
    )
    for sort in SORT_COLUMNS:
        result = search_voters(criteria, sort=sort, direction="desc", today=TODAY)
        assert [v.name for v in result.voters] == ["Alice Anderson"]
