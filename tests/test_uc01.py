"""UC01 profile approval checks against one SQL upload."""

from unittest import mock
from urllib.parse import urlencode

from sqlmodel import func, select
import pytest

from models.auditing.audit import Audit
from models.dbservice import DBService
from models.reviews import IdentificationEvidence, ProfileRequest
from models.users.account import Account
from models.users.user import User
from services.external import Email, GmailService
from services.internal import documentStorage as storage
from support.http import page_data, simulate_request
from support.uc01 import ADMIN_TOKEN, PASSWORD, POLL_TOKEN, review_data, VOTER_TOKEN


def _user(email: str) -> Account:
    user = DBService.execute(select(User).where(User.email == email)).one()
    loaded = Account.get_by_id(user.user_id)
    assert loaded is not None
    return loaded


def _open(token: str | None = ADMIN_TOKEN, **filters: str) -> tuple[int, bytes]:
    query = urlencode({"status": "Pending", **filters})
    cookie = f"session_token={token}" if token else None
    status, _, body = simulate_request("GET", f"/users?{query}", cookie=cookie)
    return status, body


def _login(email: str) -> tuple[int, list[tuple[str, str]], bytes]:
    return simulate_request("POST", "/login", {"email": email, "password": PASSWORD})


def _session_cookie(headers: list[tuple[str, str]]) -> str:
    for name, value in headers:
        if name == "Set-Cookie" and value.startswith("session_token="):
            return value.split(";", 1)[0]
    return ""


def _audit_count(user_id: int) -> int:
    return DBService.execute(
        select(func.count()).select_from(Audit).where(Audit.affected_user_id == user_id)
    ).one()


def test_administrator_sees_pending_requests_only() -> None:
    status, body = _open()
    assert status == 200
    assert b"Alice North" in body and b"Quinn Voter" in body
    assert b"Carol Administrator" in body
    assert b"Closed Applicant" not in body
    result = page_data(body)["result"]
    reviewable = [
        account
        for account in result["accounts"]
        if account["role_name"] == "Voter"
        and result["extras"][str(account["user_id"])]["request_id"]
    ]
    assert 0 < len(reviewable) < len(result["accounts"])


def test_poll_manager_sees_pending_requests() -> None:
    status, body = _open(POLL_TOKEN)
    assert status == 200
    assert b"Alice North" in body and b"Quinn Voter" in body
    data = page_data(body)
    assert all(
        account["account_status"] == "Pending" for account in data["result"]["accounts"]
    )
    assert not data["precinct_csrf_token"]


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
    extras = page_data(body)["result"]["extras"]
    assert all(
        value["submitted_at"].startswith("2026-11-01")
        for value in extras.values()
        if value["request_id"]
    )


def test_filter_requests_by_zip_code() -> None:
    status, body = _open(zip_code="00501")
    assert status == 200
    assert b"Alice North" in body and b"Carol Administrator" in body
    assert b"Quinn Voter" not in body
    extras = page_data(body)["result"]["extras"]
    assert all(value["zip_code"] == "00501" for value in extras.values())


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
    documents = page_data(body)["documents"]
    assert [document["number"] for document in documents] == [1, 2]
    assert all(document["available"] for document in documents)
    assert ("Cache-Control", "no-store") in headers
    evidence = DBService.execute(
        select(IdentificationEvidence).where(
            IdentificationEvidence.request_id == request_id
        )
    ).all()
    for item in evidence:
        status, headers, content = simulate_request(
            "GET",
            f"/requests/document?request_id={request_id}&evidence_id={item.evidence_id}",
            cookie=f"session_token={POLL_TOKEN}",
        )
        assert status == 200 and content.startswith(b"\x89PNG")
        assert ("Cache-Control", "no-store") in headers
        assert item.verified_at is None
    assert _user("quiet-applicant@example.com").account_status == "Pending"
    request = DBService.execute(
        select(ProfileRequest).where(
            ProfileRequest.applicant_user_id == applicant.user_id
        )
    ).first()
    assert request is not None and request.request_status == "Pending"
    assert _audit_count(int(applicant.user_id or 0)) == before


def _request_id(email: str) -> int:
    row = DBService.execute(
        select(ProfileRequest)
        .join(User, User.user_id == ProfileRequest.applicant_user_id)
        .where(User.email == email)
    ).first()
    assert row is not None
    return int(row.request_id)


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
        row = DBService.execute(
            select(ProfileRequest).where(ProfileRequest.request_id == request_id)
        ).first()
        assert row is not None and row.request_status == status
        assert row.reviewer_user_id == reviewer.user_id and row.reviewed_at is not None
        assert row.decision_notes == (reason or None)
        audit = DBService.execute(
            select(Audit).where(Audit.request_id == request_id)
        ).first()
        assert audit is not None and audit.actor_user_id == reviewer.user_id
        assert (
            audit.affected_user_id == applicant.user_id
            and audit.occurred_at is not None
        )
        assert audit.action == ("approval" if decision == "Approve" else "denial")
        assert audit.redacted_change_summary is None
        evidence = DBService.execute(
            select(IdentificationEvidence).where(
                IdentificationEvidence.request_id == request_id
            )
        ).all()
        assert len(evidence) == 2
        assert all(
            (
                (
                    item.verified_by_user_id == reviewer.user_id
                    and item.verified_at is not None
                )
                if decision == "Approve"
                else item.verified_at is None
            )
            for item in evidence
        )
        notified.append(message)

    with mock.patch.object(GmailService, "send_email", side_effect=send) as sender:
        response = _decide(
            email, decision, token, notes=reason, reviewer_user_id="999999"
        )
    assert response[0] == 200 and sender.call_count == 1
    assert b'"screen": "request-review"' in response[2]
    data = page_data(response[2])
    assert data["message"] == f"Application {status.lower()}."
    assert data["decision_open"] is False
    assert "Set-Cookie" not in dict(response[1])
    assert len(notified) == 1 and notified[0].to == email
    assert status.lower() in notified[0].body.lower()
    assert not reason or reason in notified[0].body
    assert (
        PASSWORD not in notified[0].body and "private_documents" not in notified[0].body
    )
    _, headers, body = _login(email)
    assert bool(_session_cookie(headers)) == (decision == "Approve")
    if decision == "Approve":
        assert page_data(body)["role"] == "Voter"
    else:
        assert b"has been denied" in body


def test_approved_voter_signs_in_with_voter_access() -> None:
    status, headers, body = _login("approved-voter@example.com")
    assert status == 200 and page_data(body)["role"] == "Voter"
    cookie = _session_cookie(headers)
    assert cookie
    assert simulate_request("GET", "/users", cookie=cookie)[0] == 403
    assert simulate_request("GET", "/requests/pending", cookie=cookie)[0] == 404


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
    request_id = _request_id("closed-applicant@example.com")
    status, headers, body = simulate_request(
        "GET",
        f"/requests/review?request_id={request_id}",
        cookie=f"session_token={POLL_TOKEN}",
    )
    assert status == 409 and b'"screen": "request-review"' in body
    assert "Set-Cookie" not in dict(headers)
    data = page_data(body)
    assert data["role"] == "Poll Manager" and data["decision_open"] is False
    assert "Only Pending Voter applications" in data["errors"]["review"]
    assert "documents" not in data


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
    row = DBService.execute(
        select(IdentificationEvidence).where(
            IdentificationEvidence.request_id == request_id
        )
    ).first()
    assert row is not None
    (storage.DOCUMENT_DIRECTORY / row.document_reference).unlink()
    before = _audit_count(int(_user(email).user_id or 0))
    status, _, body = simulate_request(
        "GET",
        f"/requests/review?request_id={request_id}",
        cookie=f"session_token={POLL_TOKEN}",
    )
    assert status == 200
    data = page_data(body)
    assert data["can_approve"] is False
    assert any(not document["available"] for document in data["documents"])
    assert _decide(email, "Approve")[0] in (400, 409)
    assert _user(email).account_status == "Pending"
    assert _audit_count(int(_user(email).user_id or 0)) == before
    if decision:
        assert _decide(email, decision)[0] == 200
        assert _user(email).account_status == "Denied"
        assert b"has been denied" in _login(email)[2]
