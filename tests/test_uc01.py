"""UC01 profile approval checks against one SQL upload."""

from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

import pytest

from db.init_db import split_statements
from models.accountdata import AccountData
from models.dbservice import DBService
from PIL import Image
from services.external import Email, GmailService
from services.internal import documentStorage as storage
from services.security.hashing import hash_password, hash_token
from support.http import simulate_request
from support.mysql_server import reset_test_data

PASSWORD = "plan-password"
PASSWORD_HASH = hash_password(PASSWORD, bytes.fromhex("11" * 16))
ADMIN_TOKEN = "admin-reviewer"
POLL_TOKEN = "poll-reviewer"
VOTER_TOKEN = "voter-reviewer"
ROUTE = "/requests/pending"
UC01_SQL = Path(__file__).resolve().parent / "support" / "uc01.sql"


@pytest.fixture(scope="module", autouse=True)
def test_input(
    test_schema: None, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[None]:
    """Load support/uc01.sql once for every check in this module."""
    reset_test_data()
    with DBService.transaction() as cursor:
        cursor.execute("SET @password_hash = %s", (PASSWORD_HASH,))
        cursor.execute("SET @admin_token_hash = %s", (hash_token(ADMIN_TOKEN),))
        cursor.execute("SET @poll_token_hash = %s", (hash_token(POLL_TOKEN),))
        cursor.execute("SET @voter_token_hash = %s", (hash_token(VOTER_TOKEN),))
        for statement in split_statements(UC01_SQL.read_text(encoding="utf-8")):
            cursor.execute(statement)

    image = BytesIO()
    Image.new("RGB", (2, 2), "white").save(image, format="PNG")
    with mock.patch.object(
        storage, "DOCUMENT_DIRECTORY", tmp_path_factory.mktemp("evidence")
    ):
        with DBService.transaction() as cursor:
            cursor.execute("SELECT request_id FROM profile_request")
            request_ids = [row["request_id"] for row in cursor.fetchall()]
            for request_id in request_ids:
                documents = storage.stage_documents(
                    [
                        storage.UploadedDocument(
                            content=image.getvalue(), document_type="image/png"
                        )
                        for _ in range(2)
                    ]
                )
                for document in documents:
                    cursor.execute(
                        "INSERT INTO identification_evidence (request_id, document_type, document_reference) "
                        "VALUES (%s, %s, %s)",
                        (
                            request_id,
                            document.document_type,
                            document.document_reference,
                        ),
                    )
        with mock.patch.object(GmailService, "send_email"):
            yield


def _user(email: str) -> AccountData:
    row = DBService.get_row(
        "SELECT user_id FROM user_record WHERE email = %s", (email,)
    )
    assert row is not None
    loaded = AccountData.get_by_id(int(row["user_id"]))
    assert loaded is not None
    return loaded


def _open(token: str | None = ADMIN_TOKEN, **filters: str) -> tuple[int, bytes]:
    query = f"?{urlencode(filters)}" if filters else ""
    cookie = f"session_token={token}" if token else None
    status, _, body = simulate_request("GET", f"{ROUTE}{query}", cookie=cookie)
    return status, body


def _login(email: str) -> tuple[int, list[tuple[str, str]], bytes]:
    return simulate_request("POST", "/login", {"email": email, "password": PASSWORD})


def _session_cookie(headers: list[tuple[str, str]]) -> str:
    for name, value in headers:
        if name == "Set-Cookie" and value.startswith("session_token="):
            return value.split(";", 1)[0]
    return ""


def _audit_count(user_id: int) -> int:
    row = DBService.get_row(
        "SELECT COUNT(*) AS total FROM audit_event WHERE affected_user_id = %s",
        (user_id,),
    )
    assert row is not None
    return int(row["total"])


def test_administrator_sees_pending_requests_only() -> None:
    status, body = _open()
    assert status == 200
    assert b"Alice North" in body and b"Quinn Voter" in body
    assert b"Carol Administrator" in body
    assert b"Processed Pat" not in body and b"Closed Applicant" not in body


def test_poll_manager_sees_pending_requests() -> None:
    status, body = _open(POLL_TOKEN)
    assert status == 200
    assert b"Alice North" in body and b"Quinn Voter" in body
    assert b"Processed Pat" not in body


def test_filter_requests_by_applicant_name() -> None:
    status, body = _open(q="Alice")
    assert status == 200
    assert b"Alice North" in body
    assert b"Quinn Voter" not in body and b"Carol Administrator" not in body


def test_filter_requests_by_date() -> None:
    status, body = _open(start_date="2026-11-01", end_date="2026-11-01")
    assert status == 200
    assert b"Alice North" in body and b"Carol Administrator" in body
    assert b"Quinn Voter" not in body


def test_filter_requests_by_zip_code() -> None:
    status, body = _open(zip_code="00501")
    assert status == 200
    assert b"Alice North" in body and b"Carol Administrator" in body
    assert b"Quinn Voter" not in body


def test_filter_requests_by_role() -> None:
    status, body = _open(role="Administrator")
    assert status == 200
    assert b"Carol Administrator" in body
    assert b"Alice North" not in body and b"Quinn Voter" not in body


def test_reviewer_can_inspect_without_deciding() -> None:
    applicant = _user("quiet-applicant@example.com")
    before = _audit_count(int(applicant.user_id or 0))
    request_id = _request_id("quiet-applicant@example.com")
    status, headers, body = simulate_request(
        "GET",
        f"/requests/review?request_id={request_id}",
        cookie=f"session_token={ADMIN_TOKEN}",
    )
    assert status == 200 and b"Quiet Applicant" in body
    assert b"quiet-applicant@example.com" in body
    assert b"Document 1" in body and b"Document 2" in body
    assert ("Cache-Control", "no-store") in headers
    evidence = DBService.get_rows(
        "SELECT evidence_id, verified_at FROM identification_evidence WHERE request_id = %s",
        (request_id,),
    )
    for item in evidence:
        status, headers, content = simulate_request(
            "GET",
            f"/requests/document?request_id={request_id}&evidence_id={item['evidence_id']}",
            cookie=f"session_token={POLL_TOKEN}",
        )
        assert status == 200 and content.startswith(b"\x89PNG")
        assert ("Cache-Control", "no-store") in headers
        assert item["verified_at"] is None
    assert _user("quiet-applicant@example.com").account_status == "Pending"
    request = DBService.get_row(
        "SELECT request_status FROM profile_request WHERE applicant_user_id = %s",
        (applicant.user_id,),
    )
    assert request is not None and request["request_status"] == "Pending"
    assert _audit_count(int(applicant.user_id or 0)) == before


def _request_id(email: str) -> int:
    row = DBService.get_row(
        "SELECT pr.request_id FROM profile_request pr JOIN user_record ur "
        "ON ur.user_id = pr.applicant_user_id WHERE ur.email = %s",
        (email,),
    )
    assert row is not None
    return int(row["request_id"])


def _decide(
    email: str, decision: str, token: str = ADMIN_TOKEN, **extra: str
) -> tuple[int, list[tuple[str, str]], bytes]:
    return simulate_request(
        "POST",
        "/requests/decision",
        {"request_id": str(_request_id(email)), "decision": decision, **extra},
        cookie=f"session_token={token}",
    )


@pytest.mark.parametrize(
    "decision,email,token,reason",
    [
        ("Approve", "approve-applicant@example.com", POLL_TOKEN, ""),
        (
            "Deny",
            "deny-applicant@example.com",
            ADMIN_TOKEN,
            "Documents do not support the application.",
        ),
    ],
)
def test_reviewer_saves_decision_and_notifies(
    decision: str, email: str, token: str, reason: str
) -> None:
    applicant = _user(email)
    reviewer = _user(
        "poll-reviewer@example.com"
        if token == POLL_TOKEN
        else "admin-reviewer@example.com"
    )
    status = "Approved" if decision == "Approve" else "Denied"
    request_id = _request_id(email)
    notified: list[Email] = []

    def send(message: Email) -> None:
        # Read through a separate connection: the full decision must already be committed.
        saved = _user(email)
        assert saved.account_status == status and saved.role_name == "Voter"
        row = DBService.get_row(
            "SELECT * FROM profile_request WHERE request_id = %s", (request_id,)
        )
        assert row is not None and row["request_status"] == status
        assert (
            row["reviewer_user_id"] == reviewer.user_id
            and row["reviewed_at"] is not None
        )
        assert row["decision_notes"] == (reason or None)
        audit = DBService.get_row(
            "SELECT * FROM audit_event WHERE request_id = %s",
            (request_id,),
        )
        assert audit is not None and audit["actor_user_id"] == reviewer.user_id
        assert (
            audit["affected_user_id"] == applicant.user_id
            and audit["occurred_at"] is not None
        )
        assert audit["action"] == ("approval" if decision == "Approve" else "denial")
        assert audit["redacted_change_summary"] is None
        evidence = DBService.get_rows(
            "SELECT * FROM identification_evidence WHERE request_id = %s", (request_id,)
        )
        assert len(evidence) == 2
        assert all(
            (
                (
                    item["verified_by_user_id"] == reviewer.user_id
                    and item["verified_at"] is not None
                )
                if decision == "Approve"
                else item["verified_at"] is None
            )
            for item in evidence
        )
        notified.append(message)

    with mock.patch.object(GmailService, "send_email", side_effect=send) as sender:
        response = _decide(
            email, decision, token, notes=reason, reviewer_user_id="999999"
        )
    assert response[0] == 200 and sender.call_count == 1
    assert len(notified) == 1 and notified[0].to == email
    assert status.lower() in notified[0].body.lower()
    assert not reason or reason in notified[0].body
    assert (
        PASSWORD not in notified[0].body and "private_documents" not in notified[0].body
    )
    _, headers, body = _login(email)
    assert bool(_session_cookie(headers)) == (decision == "Approve")
    assert (b"Welcome," if decision == "Approve" else b"has been denied") in body


def test_approved_voter_signs_in_with_voter_access() -> None:
    status, headers, body = _login("approved-voter@example.com")
    assert status == 200 and b"Welcome," in body
    cookie = _session_cookie(headers)
    assert cookie
    assert simulate_request("GET", "/users", cookie=cookie)[0] == 403
    assert simulate_request("GET", ROUTE, cookie=cookie)[0] == 403


def test_pending_applicant_cannot_sign_in() -> None:
    _, headers, body = _login("pending-login@example.com")
    assert b"pending approval" in body and _session_cookie(headers) == ""


def test_denied_applicant_cannot_sign_in() -> None:
    _, headers, body = _login("denied-login@example.com")
    assert b"has been denied" in body and _session_cookie(headers) == ""


def test_failed_notification_keeps_the_decision(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("ERROR", logger="services.account_audit")
    with mock.patch.object(
        GmailService, "send_email", side_effect=RuntimeError("mail down")
    ) as sender:
        assert _decide("notify-applicant@example.com", "Approve")[0] == 200
    assert sender.call_count == 1
    assert _user("notify-applicant@example.com").account_status == "Approved"
    assert "RuntimeError" in caplog.text


def test_second_decision_keeps_the_original() -> None:
    applicant = _user("closed-applicant@example.com")
    before = _audit_count(int(applicant.user_id or 0))
    with mock.patch.object(GmailService, "send_email") as sender:
        assert _decide("closed-applicant@example.com", "Deny")[0] == 409
    assert _user("closed-applicant@example.com").account_status == "Approved"
    assert _audit_count(int(applicant.user_id or 0)) == before
    sender.assert_not_called()


def test_anonymous_visitor_cannot_view_requests() -> None:
    status, body = _open(None)
    assert status == 401 and b"Alice North" not in body
    request_id = _request_id("quiet-applicant@example.com")
    for path in (
        f"/requests/review?request_id={request_id}",
        f"/requests/document?request_id={request_id}&evidence_id=1",
    ):
        assert simulate_request("GET", path)[0] == 401
        assert (
            simulate_request("GET", path, cookie=f"session_token={VOTER_TOKEN}")[0]
            == 403
        )
    assert (
        simulate_request(
            "POST",
            "/requests/decision",
            {"request_id": request_id, "decision": "Approve"},
        )[0]
        == 401
    )


def test_voter_cannot_review_or_approve() -> None:
    status, body = _open(VOTER_TOKEN)
    assert status == 403 and b"Alice North" not in body
    assert _decide("quiet-applicant@example.com", "Approve", VOTER_TOKEN)[0] == 403
    assert _user("quiet-applicant@example.com").account_status == "Pending"


def test_forged_reviewer_cannot_change_the_decision() -> None:
    assert (
        _decide("quiet-applicant@example.com", "Approve", "forged-reviewer")[0] == 401
    )
    assert _decide("quiet-applicant@example.com", "Activate")[0] == 400
    assert _user("quiet-applicant@example.com").account_status == "Pending"


@pytest.mark.parametrize("decision", [None, "Deny"])
def test_missing_evidence_blocks_approval_but_allows_pending_or_denial(
    decision: str | None,
) -> None:
    email = "alice-north@example.com" if decision is None else "quinn-voter@example.com"
    request_id = _request_id(email)
    row = DBService.get_row(
        "SELECT document_reference FROM identification_evidence WHERE request_id = %s LIMIT 1",
        (request_id,),
    )
    assert row is not None
    (storage.DOCUMENT_DIRECTORY / row["document_reference"]).unlink()
    before = _audit_count(int(_user(email).user_id or 0))
    status, _, body = simulate_request(
        "GET",
        f"/requests/review?request_id={request_id}",
        cookie=f"session_token={POLL_TOKEN}",
    )
    assert status == 200 and b"missing or unreadable" in body and b"disabled" in body
    assert _decide(email, "Approve")[0] in (400, 409)
    assert _user(email).account_status == "Pending"
    assert _audit_count(int(_user(email).user_id or 0)) == before
    if decision:
        assert _decide(email, decision)[0] == 200
        assert _user(email).account_status == "Denied"
        assert b"has been denied" in _login(email)[2]
