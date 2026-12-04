"""UC03 ballot contracts from HTTP setup through voting cutoff."""

from datetime import datetime
import json

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlmodel import select

from models import ballot_aggregation
from models.auditing import ballot_audit
from models.auditing.audit import Audit
from models.auditing.audit_action import AuditAction
from models.dbservice import DBService
from models.elections.ballot import Ballot, BallotApproval
from models.elections.candidate import Candidate
from models.elections.election import Election
from models.elections.election_precinct import ElectionPrecinct
from models.elections.race import Race
from models.elections.race_applicability import RaceApplicability
from models.geographic.dependencies import count_dependencies
from models.geographic.errors import GeographyValidationError
from models.geographic.precinct import Precinct
from services.internal import ballotService as ballots
from services.security.ballot_tokens import preview_proof, verify_preview_proof
from services.security.hashing import generate_csrf_token, validate_csrf_token
from support.http import simulate_request

from support.uc03 import ACTIVATE, APPROVE_DATA, CREATE_DATA, GENERATE, LIST, SETUP
from support.uc03 import PREVIEW, PREVIEW_DATA, QUERY, SETUP_DATA, STATUS
from support.uc03 import BEFORE, CUTOFF, END, OPENING, PAIR, at_time, draft, reviewed
from support.uc03 import approve, election, http_review, request


def test_approval_parses_utc_and_rejects_invalid_intervals():
    def parse(start, end):
        return BallotApproval.model_validate(
            dict(
                expected_revision=1,
                proof="review",
                confirmed=True,
                local_start=start,
                local_end=end,
            )
        )

    parsed = parse(OPENING, CUTOFF)
    assert parsed.local_start == datetime.fromisoformat(OPENING)
    assert parsed.local_end == datetime.fromisoformat(CUTOFF)
    for start, error in ((OPENING + "+00:00", "timezone"), (CUTOFF, "after")):
        with pytest.raises(ValueError, match=error):
            parse(start, CUTOFF)


def test_ballot_tokens_bind_session_action_and_revision():
    token, path = "session", ACTIVATE
    snapshot = dict(ballot_id=7, revision=2, digest="abc")
    proof, csrf = preview_proof(token, **snapshot), generate_csrf_token(token, path)
    assert verify_preview_proof(token, proof, **snapshot)
    assert validate_csrf_token(token, path, csrf)
    for invalid in (None, "", proof + "0", "ñ", csrf):
        assert not verify_preview_proof(token, invalid, **snapshot)
    for invalid in (None, "", csrf + "0", proof):
        assert not validate_csrf_token(token, path, invalid)
    for other in (None, "second-session"):
        assert not verify_preview_proof(other, proof, **snapshot)
        assert not validate_csrf_token(other, path, csrf)
    for field, value in (("ballot_id", 8), ("revision", 3), ("digest", "def")):
        assert not verify_preview_proof(token, proof, **{**snapshot, field: value})
    assert not validate_csrf_token(token, GENERATE, csrf)


def test_ballot_http_access_and_picker(election):
    admin, manager, voter = election
    preview = PREVIEW_DATA
    request(preview, status=401)
    request(preview, voter.cookie, status=403)
    for section in ("", "/preview", "/approve"):
        request(
            f"/ballots{section}/data?election_id=1&precinct_id=2",
            manager.cookie,
            status=403,
        )
    for section in ("new", "setup"):
        request(f"/ballots/{section}/data", manager.cookie, status=403)
    request(
        preview.replace("precinct_id=1", "precinct_id=bad"), admin.cookie, status=400
    )
    request("/ballots/data?election_name=" + "a" * 256, admin.cookie, status=400)
    assert request("/ballots/data?precinct_search=%25", admin.cookie)[0]["pairs"] == []
    for query, count in (
        ("election_name=pri", 2),
        ("precinct_search=north", 1),
        ("election_name=pri&precinct_search=north%2C+city", 1),
    ):
        assert len(request(f"{LIST}?{query}", admin.cookie)[0]["pairs"]) == count
    assert request(preview, manager.cookie)[0]["snapshot"] is None
    assert (
        request("/ballots/data?precinct_search=South", manager.cookie)[0]["pairs"] == []
    )
    code, _, shell = simulate_request("GET", PREVIEW + QUERY, cookie=manager.cookie)
    assert code == 200 and b"/static/js/ballots.js" in shell
    assert b'aria-current="page">Ballot System</a>' in shell
    assert simulate_request("GET", "/ballots", cookie=admin.cookie)[0] == 200
    assert (
        simulate_request("GET", PREVIEW + "?election_id=bad", cookie=admin.cookie)[0]
        == 400
    )
    for name in ("ballots", "ballot_screens", "ballot_preview"):
        status, headers, _ = simulate_request("GET", f"/static/js/{name}.js")
        assert status == 200 and "javascript" in dict(headers)["Content-Type"]


def test_ballot_http_create_approve_edit_and_review_again(
    election, monkeypatch, caplog
):
    admin, manager, _ = election
    setup = request(SETUP_DATA, admin.cookie)[0]
    assert setup["revision"] is None
    assert "new_race_version" not in setup
    assert "races" not in setup
    request(SETUP, manager.cookie, fields=PAIR, status=403)
    request(SETUP, admin.cookie, fields=PAIR, status=403)
    error, _ = request(
        SETUP,
        admin.cookie,
        fields={
            **PAIR,
            "csrf_token": generate_csrf_token(admin.token, SETUP),
            "expected_revision": "1",
            "name": "At-large",
            "new_candidates": "Avery",
        },
        status=400,
    )
    assert error["error"] == "Unexpected ballot fields."
    assert [race.name for race in Race.list_for_election(1)] == [
        "Unlinked",
        "<script>",
        "Council",
    ]
    request(GENERATE, admin.cookie, fields=PAIR, status=403)
    generate = {**PAIR, "csrf_token": setup["csrf"]}
    request(
        GENERATE, admin.cookie, fields={**generate, "action": "activate"}, status=400
    )

    def fail_audit(**_event):
        raise SQLAlchemyError("private audit details")

    with monkeypatch.context() as patch:
        patch.setattr(ballot_audit, "record_ballot", fail_audit)
        error, _ = request(GENERATE, admin.cookie, fields=generate, status=503)
        assert "private audit details" not in error["error"] + caplog.text
    assert DBService.execute(select(Ballot)).all() == []
    for _ in range(2):
        result, _ = request(GENERATE, admin.cookie, fields=generate)
        assert result == {"location": PREVIEW + QUERY}
    assert [
        row["precinct_id"] for row in request(CREATE_DATA, admin.cookie)[0]["pairs"]
    ] == [2]
    (row,) = request(LIST, manager.cookie)[0]["pairs"]
    assert row["ready_for_approval"] and not row["can_edit"]
    assert request(APPROVE_DATA, manager.cookie)[0]["form"] is None
    snapshot, form = http_review(manager)
    assert snapshot["revision"] == 1 and snapshot["precinct_name"] == "North"
    assert [
        (race["name"], [c["name"] for c in race["candidates"]])
        for race in snapshot["races"]
    ] == [
        ("<script>", ["A", "B"]),
        ("Council", ["C"]),
    ]
    request(ACTIVATE, manager.cookie, fields={**form, "confirmed": ""}, status=400)
    request(ACTIVATE, admin.cookie, fields=form, status=403)
    for _ in range(2):
        result, _ = request(ACTIVATE, manager.cookie, fields=form)
        assert result == {"location": "/ballots" + QUERY}
    saved = request(STATUS, admin.cookie)[0]
    assert (
        saved["status"] == "Pending" and saved["can_edit"] and "snapshot" not in saved
    )
    assert saved["activation_start"] == OPENING.replace("T", " ") + ":00"
    assert saved["activation_end"] == CUTOFF.replace("T", " ") + ":00"

    setup = request(SETUP_DATA, admin.cookie)[0]
    edit = dict(
        **PAIR,
        csrf_token=setup["csrf"],
        expected_revision=setup["revision"],
        confirmed="yes",
    )
    request(SETUP, admin.cookie, fields={**edit, "new_candidates": "Avery"}, status=400)
    request(SETUP, admin.cookie, fields={**edit, "confirmed": ""}, status=400)
    Candidate.update(3, name="Revised C", actor_user_id=admin.user_id)
    with monkeypatch.context() as patch:
        patch.setattr(ballot_audit, "record_ballot", fail_audit)
        request(SETUP, admin.cookie, fields=edit, status=503)
        assert request(SETUP_DATA, admin.cookie)[0] == setup
        assert request(PREVIEW_DATA, admin.cookie)[0]["snapshot"] == snapshot | {
            "revision": 2
        }
    result, _ = request(SETUP, admin.cookie, fields=edit)
    assert result == {"location": PREVIEW + QUERY}
    request(SETUP, admin.cookie, fields=edit, status=409)
    request(ACTIVATE, manager.cookie, fields=form, status=409)
    revised, admin_form = http_review(admin)
    assert revised["revision"] == 3 and revised["races"][-1] == {
        "name": "Council",
        "candidates": [{"name": "Revised C"}],
    }
    updated = request(STATUS, admin.cookie)[0]
    assert updated["status"] == "Draft" and updated["activation_start"] is None
    request(
        ACTIVATE,
        admin.cookie,
        fields={**admin_form, "proof": form["proof"]},
        status=409,
    )
    request(ACTIVATE, admin.cookie, fields=admin_form)
    with monkeypatch.context() as patch:
        patch.setattr(
            ballot_aggregation, "database_utc_now", lambda: datetime.fromisoformat(END)
        )
        request(SETUP_DATA, admin.cookie, status=409)
    events = DBService.execute(select(Audit).order_by(Audit.audit_id)).all()
    assert [e.action for e in events] == [
        "ballot_generated",
        "ballot_approved",
        "ballot_regenerated",
        "ballot_approved",
    ]
    assert (events[1].actor_user_id, events[3].actor_user_id) == (
        manager.user_id,
        admin.user_id,
    )
    assert {(e.table_name, e.row_id) for e in events} == {("ballot", events[0].row_id)}
    assert json.loads(events[1].redacted_change_summary or "") == dict(
        **PAIR,
        revision=2,
        activation_start=OPENING + ":00",
        activation_end=CUTOFF + ":00",
    )
    assert form["proof"] not in caplog.text and form["csrf_token"] not in caplog.text
    appended = events[1].update(row_id=events[0].row_id + 1)
    assert appended.audit_id != events[1].audit_id
    original = DBService.execute(
        select(Audit).where(Audit.audit_id == events[1].audit_id)
    ).one()
    assert original.row_id == events[0].row_id
    DBService.execute(text("UPDATE ballot SET snapshot = JSON_OBJECT()"))
    rows = request(CREATE_DATA, admin.cookie)[0]["pairs"]
    assert [row["precinct_id"] for row in rows] == [2]


def test_generation_validates_roles_and_sources(election):
    admin, manager, voter = election
    for actor in (manager, voter):
        with pytest.raises(ballots.BallotAccessError):
            draft(actor)
    for precinct, message in ((99, "participate"), (2, "applicable race")):
        with pytest.raises(ballots.BallotError, match=message):
            ballots.generate_ballot(admin.user_id, 1, precinct)
    with pytest.raises(ballots.BallotConflictError, match="starts"), at_time(OPENING):
        draft(admin)
    DBService.execute(text("DELETE FROM candidate WHERE candidate_id = 3"))
    with pytest.raises(ballots.BallotError, match="candidate"):
        draft(admin)
    assert DBService.execute(select(Ballot)).all() == []
    assert DBService.execute(select(Audit)).all() == []


def test_opening_screens_uses_ordinary_reads(election):
    admin, manager, _ = election
    ballot = draft(admin)
    statements = []

    def record_sql(_connection, _cursor, statement, *_args):
        statements.append(statement.upper())

    engine = DBService.engine()
    event.listen(engine, "before_cursor_execute", record_sql)
    try:
        assert ballots.preview_ballot(manager.user_id, **PAIR).snapshot
        assert ballots.ballot_setup(admin.user_id, **PAIR).ballot
        assert all("FOR UPDATE" not in sql for sql in statements)
        statements.clear()
        assert approve(manager, reviewed(ballot, manager)).status == "Pending"
        assert any("FOR UPDATE" in sql for sql in statements)
    finally:
        event.remove(engine, "before_cursor_execute", record_sql)
    with at_time(OPENING):
        assert ballots.preview_ballot(manager.user_id, **PAIR).status == "Active"
    assert len(DBService.execute(select(Audit)).all()) == 2


@pytest.mark.parametrize("changed", ["candidate", "window"])
def test_ballot_regeneration_invalidates_review(election, changed):
    admin, manager, _ = election
    first = draft(admin)
    form = reviewed(first, manager, cutoff="2030-01-12T17:00")
    pending = approve(manager, form)
    with pytest.raises(ballots.BallotConflictError), at_time(BEFORE):
        ballots.require_available_ballot(**PAIR)
    if changed == "candidate":
        Candidate.update(3, name="Revised C", actor_user_id=admin.user_id)
    else:
        Election(election_id=1).update(end_date=datetime(2030, 1, 15, 20))
    outdated = ballots.preview_ballot(manager.user_id, **PAIR)
    assert outdated.outdated and outdated.snapshot == pending.snapshot
    with pytest.raises(ballots.BallotConflictError), at_time(OPENING):
        ballots.require_available_ballot(**PAIR)
    with pytest.raises(ballots.BallotConflictError, match="outdated"):
        approve(manager, form)
    args = dict(**PAIR, expected_revision=pending.ballot.revision)
    with pytest.raises(ballots.BallotError, match="Confirm"):
        ballots.regenerate_ballot(admin.user_id, confirmed=False, **args)
    revised = ballots.regenerate_ballot(admin.user_id, confirmed=True, **args)
    assert revised.ballot.ballot_id == first.ballot.ballot_id
    assert revised.status == "Draft" and revised.ballot.revision == 3
    assert revised.ballot.activation_start is revised.ballot.activation_end is None
    assert revised.snapshot != pending.snapshot
    with pytest.raises(ballots.BallotConflictError, match="version changed"):
        ballots.regenerate_ballot(admin.user_id, confirmed=True, **args)
    with pytest.raises(ballots.BallotConflictError, match="changed"):
        approve(manager, form)
    assert approve(manager, reviewed(revised, manager)).status == "Pending"


def test_approval_rechecks_actor_and_interval(election):
    admin, manager, voter = election
    ballot = draft(admin)
    form = reviewed(ballot, manager)
    with pytest.raises(ballots.BallotError, match="Confirm"):
        approve(manager, form.model_copy(update={"confirmed": False}))
    with pytest.raises(ballots.BallotAccessError):
        approve(voter, reviewed(ballot, voter))
    DBService.execute(text("UPDATE manager_assignment SET precinct_id = 2"))
    with pytest.raises(ballots.BallotAccessError):
        approve(manager, form)
    DBService.execute(text("UPDATE manager_assignment SET precinct_id = 1"))
    for times in ({"opening": "2030-01-07T08:59"}, {"cutoff": "2030-01-15T09:00"}):
        with pytest.raises(ballots.BallotError, match="election window"):
            approve(manager, reviewed(ballot, manager, **times))
    with (
        pytest.raises(ballots.BallotError, match="after the current time"),
        at_time(CUTOFF),
    ):
        approve(manager, form)
    with at_time(END):
        assert ballots.preview_ballot(admin.user_id, **PAIR).status == "Inactive"
    pending = approve(manager, form)
    with pytest.raises(ballots.BallotConflictError, match="fixed"), at_time(OPENING):
        approve(manager, reviewed(pending, manager, opening="2030-01-08T09:00"))
    DBService.execute(
        text(
            "UPDATE account SET role_id = (SELECT role_id FROM role WHERE role_name = 'Voter') "
            f"WHERE user_id = {manager.user_id}"
        )
    )
    with pytest.raises(ballots.BallotAccessError):
        approve(manager, form)


def test_vote_guard_checks_current_revision_cutoff_and_transaction(election):
    admin, manager, _ = election
    check = ballots.require_available_ballot
    with pytest.raises(ballots.BallotError, match="transaction"):
        check(**PAIR)
    with pytest.raises(ballots.BallotConflictError), at_time(BEFORE):
        check(**PAIR)
    ballot = draft(admin)
    with pytest.raises(ballots.BallotConflictError), at_time(OPENING):
        check(**PAIR)
    form = reviewed(ballot, manager)
    with at_time(OPENING):
        active = approve(manager, form)
        assert active.status == "Active"
        assert approve(manager, form).ballot == active.ballot
    with at_time("2030-01-09T16:59:59"):
        context = check(**PAIR)
        assert (context.ballot_id, context.revision) == (active.ballot.ballot_id, 2)
        DBService.execute(
            text("INSERT INTO race (election_id, name) VALUES (1, 'Accepted')")
        )
    with pytest.raises(RuntimeError, match="rollback"), at_time(OPENING):
        check(**PAIR)
        DBService.execute(
            text("INSERT INTO race (election_id, name) VALUES (1, 'Rolled back')")
        )
        raise RuntimeError("force rollback")
    for clock in (CUTOFF, "2030-01-09T17:00:01"):
        with pytest.raises(ballots.BallotConflictError), at_time(clock):
            check(**PAIR)
    with pytest.raises(ballots.BallotConflictError, match="Inactive"), at_time(CUTOFF):
        approve(manager, form)
    with pytest.raises(ballots.BallotConflictError), at_time(CUTOFF):
        ballots.regenerate_ballot(
            admin.user_id, confirmed=True, expected_revision=2, **PAIR
        )
    with at_time(CUTOFF):
        assert draft(admin).status == "Inactive"
    assert DBService.execute(
        text("SELECT name FROM race WHERE name IN ('Accepted', 'Rolled back')")
    ).scalars().all() == ["Accepted"]


def test_ballot_write_or_audit_failure_rolls_back(election):
    admin, manager, _ = election
    before = draft(admin)
    form = reviewed(before, manager)
    for table, statement in (("ballot", "UPDATE"), ("audit_event", "INSERT")):
        with DBService.engine().begin() as db:
            db.exec_driver_sql(
                f"CREATE TRIGGER reject_ballot_test BEFORE {statement} ON {table} "
                "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'test write failure'"
            )
        try:
            with pytest.raises(SQLAlchemyError):
                approve(manager, form)
            with pytest.raises(SQLAlchemyError):
                ballots.regenerate_ballot(
                    admin.user_id, expected_revision=1, confirmed=True, **PAIR
                )
            assert ballots.preview_ballot(admin.user_id, **PAIR).ballot == before.ballot
            assert len(DBService.execute(select(Audit)).all()) == 1
        finally:
            with DBService.engine().begin() as db:
                db.exec_driver_sql("DROP TRIGGER reject_ballot_test")


def test_caught_nested_ballot_failure_rolls_back_outer_write(election):
    admin, manager, _ = election
    with pytest.raises(RuntimeError, match="nested database operation failed"):
        with DBService.transaction():
            draft(admin)
            with pytest.raises(ballots.BallotAccessError):
                draft(manager)
    assert DBService.execute(select(Ballot)).all() == []
    assert DBService.execute(select(Audit)).all() == []


def test_retained_ballot_protects_parents_and_rejects_invalid_storage(election):
    admin, _, _ = election
    stored = draft(admin).ballot
    assert [row.text() for row in count_dependencies("precinct", 1)] == [
        "1 election",
        "1 ballot",
    ]
    link = ElectionPrecinct(**PAIR)
    for remove in (Election(election_id=1).remove, link.remove):
        with pytest.raises(ValueError, match="ballot"):
            remove()
    with pytest.raises(ValueError, match="ballot"):
        link.update(precinct_id=2)
    with pytest.raises(GeographyValidationError) as failure:
        Precinct.get_by_id(1).remove(actor_user_id=admin.user_id)
    assert "ballot" in failure.value.errors["save"]
    for query in (
        "INSERT INTO ballot (election_id, precinct_id, snapshot) VALUES (1, 1, JSON_OBJECT())",
        "DELETE FROM election WHERE election_id = 1",
        "DELETE FROM election_precinct WHERE election_id = 1 AND precinct_id = 1",
        "DELETE FROM precinct WHERE precinct_id = 1",
    ):
        with pytest.raises(IntegrityError):
            DBService.execute(text(query))
    for change in (
        "revision = 0",
        "activation_start = '2030-01-07'",
        "activation_start = '2030-01-08', activation_end = '2030-01-07'",
    ):
        with pytest.raises(OperationalError) as error:
            DBService.execute(text(f"UPDATE ballot SET {change}"))
        assert error.value.orig.args[0] == 3819
    assert ballots.preview_ballot(admin.user_id, **PAIR).ballot == stored


def test_ballot_audit_rejects_secret_metadata():
    with pytest.raises(ValueError, match="Invalid ballot audit summary"):
        Audit.create(
            actor_user_id=1,
            action=AuditAction.BALLOT_GENERATED,
            table_name="ballot",
            row_id=7,
            redacted_change_summary=json.dumps(
                dict(**PAIR, revision=3, proof="untrusted")
            ),
        )


def test_started_ballot_freezes_sources_and_election_window(election):
    admin, _, _ = election
    draft(admin)
    actor = {"actor_user_id": admin.user_id}
    actions = (
        lambda: Race.update(1, name="Revised", **actor),
        lambda: RaceApplicability.remove(race_id=1, **PAIR, **actor),
        lambda: Election(election_id=1).update(end_date=datetime(2030, 1, 15)),
    )
    for change in actions:
        with pytest.raises(ValueError, match="frozen|started"), at_time(OPENING):
            change()
    with pytest.raises(GeographyValidationError) as error, at_time(OPENING):
        Precinct.get_by_id(1).update(precinct_name="Revised North", **actor)
    assert "started" in error.value.errors["save"]
