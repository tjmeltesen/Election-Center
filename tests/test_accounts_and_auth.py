"""Tests for accounts, authentication, recovery, registration, reviews, and audit."""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.utils import timezone

from accounts.models import (
    Account,
    AccountRole,
    AccountStatus,
    Address,
    IdentificationEvidence,
    PasswordReset,
    ProfileRequest,
    RequestStatus,
)
from accounts.services import register_voter
from auditing.models import AuditAction, AuditEvent
from geography.models import City, County, Precinct, PrecinctZipCoverage, State
from tests.conftest import make_png_upload

pytestmark = pytest.mark.django_db


def _make_account(
    email: str,
    password: str = "secret123",
    *,
    role: str = AccountRole.VOTER,
    account_status: str = AccountStatus.APPROVED,
    must_change_password: bool = False,
    phone: str | None = None,
    carrier: str = "Other",
    dob: date | None = date(1990, 5, 15),
    name: str = "Test User",
    precinct: Precinct | None = None,
) -> Account:
    return Account.objects.create_user(
        email=email,
        password=password,
        name=name,
        role=role,
        account_status=account_status,
        must_change_password=must_change_password,
        phone=phone,
        carrier=carrier,
        dob=dob,
        precinct=precinct,
    )


def _make_geo() -> tuple[State, County, City, Precinct]:
    state = State.objects.create(state_code="CA", state_name="California")
    county = County.objects.create(state=state, county_name="Alameda")
    city = City.objects.create(county=county, city_name="Oakland")
    precinct = Precinct.objects.create(city=city, precinct_name="Precinct 1")
    return state, county, city, precinct


def _register_pending_voter(
    *,
    email: str = "applicant@example.com",
    phone: str = "5551112222",
    zip_code: str = "94601",
    zip_plus4: str = "1234",
    city: City | None = None,
) -> Account:
    return register_voter(
        {
            "name": "Alice Applicant",
            "email": email,
            "password": "password123",
            "confirm_password": "password123",
            "phone": phone,
            "carrier": "AT_T",
            "dob": "1992-03-14",
            "street": "100 Main St",
            "zip_code": zip_code,
            "zip_plus4": zip_plus4,
            "city_id": city.city_id if city else "",
        },
        [make_png_upload("front.png"), make_png_upload("back.png")],
    )


def test_public_get_routes(client: Client) -> None:
    expected_statuses = {
        "/": 200,
        "/help": 200,
        "/voting-guide": 200,
        "/login_form.html": 200,
        "/register_form.html": 200,
        "/recovery.html": 200,
        "/404.html": 404,
    }
    for path, status_code in expected_statuses.items():
        response = client.get(path)
        assert response.status_code == status_code, path

    voter = _make_account("active@example.com")
    client.force_login(voter)
    response = client.get("/")
    assert response.status_code == 302
    assert response.headers["Location"] == "/home"


def test_login_lockout_reset_and_status_blocks(client: Client) -> None:
    voter = _make_account("voter@example.com", "goodpass1")
    Account.objects.filter(pk=voter.pk).update(failed_attempts=2)

    ok_res = client.post("/login", {"email": "voter@example.com", "password": "goodpass1"})
    assert ok_res.status_code == 302
    assert ok_res.headers["Location"] == "/home"
    voter.refresh_from_db()
    assert voter.failed_attempts == 0
    assert voter.locked_until is None
    client.get("/logout")

    for expected_attempts in (1, 2):
        fail_res = client.post(
            "/login", {"email": "voter@example.com", "password": "wrongpass"}
        )
        assert fail_res.status_code == 401
        voter.refresh_from_db()
        assert voter.failed_attempts == expected_attempts
        assert voter.locked_until is None

    lock_res = client.post(
        "/login", {"email": "voter@example.com", "password": "wrongpass"}
    )
    assert lock_res.status_code == 403
    voter.refresh_from_db()
    assert voter.failed_attempts == 3
    assert voter.locked_until is not None
    assert voter.locked_until > timezone.now()

    blocked_good = client.post(
        "/login", {"email": "voter@example.com", "password": "goodpass1"}
    )
    assert blocked_good.status_code == 403

    for status_value in (
        AccountStatus.PENDING,
        AccountStatus.DENIED,
        AccountStatus.SUSPENDED,
    ):
        acct = _make_account(
            f"{status_value.lower()}@example.com",
            "goodpass1",
            account_status=status_value,
        )
        res = client.post("/login", {"email": acct.email, "password": "goodpass1"})
        assert res.status_code == 403


def test_password_setup_blocks_home_until_changed(client: Client) -> None:
    user = _make_account(
        "setup@example.com",
        "TempPass1",
        must_change_password=True,
    )

    login_res = client.post(
        "/login", {"email": "setup@example.com", "password": "TempPass1"}
    )
    assert login_res.status_code == 302
    assert login_res.headers["Location"] == "/password-setup"

    assert client.get("/home").status_code == 302
    assert client.get("/home").headers["Location"] == "/login_form.html"
    assert client.get("/password-setup").status_code == 200

    same_res = client.post(
        "/password-setup",
        {"new_password": "TempPass1", "confirm_password": "TempPass1"},
    )
    assert same_res.status_code == 400

    done_res = client.post(
        "/password-setup",
        {"new_password": "NewSecure9", "confirm_password": "NewSecure9"},
    )
    assert done_res.status_code == 302
    assert done_res.headers["Location"] == "/login_form.html"

    user.refresh_from_db()
    assert user.must_change_password is False

    # Already-authenticated session with must_change_password=True is also redirected off /home.
    client.force_login(user)
    Account.objects.filter(pk=user.pk).update(must_change_password=True)
    forced_res = client.get("/home")
    assert forced_res.status_code == 302
    assert forced_res.headers["Location"] == "/password-setup"
    Account.objects.filter(pk=user.pk).update(must_change_password=False)
    client.get("/logout")

    final_login = client.post(
        "/login", {"email": "setup@example.com", "password": "NewSecure9"}
    )
    assert final_login.status_code == 302
    assert final_login.headers["Location"] == "/home"
    assert client.get("/home").status_code == 200


def test_password_recovery_and_wrong_code_attempt_limit(client: Client) -> None:
    user = _make_account("recover@example.com", "OldPass123")

    start_res = client.post("/password-recovery", {"identifier": "recover@example.com"})
    assert start_res.status_code == 302
    assert start_res.headers["Location"] == "/code_confirmation.html"
    assert "recovery_token" in start_res.cookies
    assert len(mail.outbox) == 1
    match = re.search(r"(\d{6})", mail.outbox[0].body)
    assert match is not None
    first_code = match.group(1)
    wrong_code = "000000" if first_code != "000000" else "999999"

    for attempt in range(1, 6):
        bad_res = client.post("/code-confirmation", {"code": wrong_code})
        assert bad_res.status_code == 400
        reset = PasswordReset.objects.filter(user=user).order_by("-reset_id").first()
        assert reset is not None
        assert reset.attempts == attempt

    # Exhausted after 5 wrong attempts even when submitting the valid code.
    exhausted_res = client.post("/code-confirmation", {"code": first_code})
    assert exhausted_res.status_code == 400

    mail.outbox.clear()
    client.post("/password-recovery", {"identifier": "recover@example.com"})
    match2 = re.search(r"(\d{6})", mail.outbox[0].body)
    assert match2 is not None
    valid_code = match2.group(1)

    verify_res = client.post("/code-confirmation", {"code": valid_code})
    assert verify_res.status_code == 302
    assert verify_res.headers["Location"] == "/new_password.html"

    reset_res = client.post(
        "/new-password",
        {"new_password": "BrandNew99", "confirm_password": "BrandNew99"},
    )
    assert reset_res.status_code == 302
    assert reset_res.headers["Location"] == "/login_form.html"
    assert reset_res.cookies["recovery_token"].value == ""

    assert (
        client.post(
            "/login", {"email": "recover@example.com", "password": "OldPass123"}
        ).status_code
        == 401
    )
    good_res = client.post(
        "/login", {"email": "recover@example.com", "password": "BrandNew99"}
    )
    assert good_res.status_code == 302
    assert good_res.headers["Location"] == "/home"


def test_voter_registration_uploads_validation_and_auto_precinct(
    client: Client, settings
) -> None:
    _, _, city, precinct = _make_geo()
    PrecinctZipCoverage.objects.create(
        zip_code="94601", zip_plus4="4321", precinct=precinct
    )

    # Single upload rejected
    one_file_res = client.post(
        "/register",
        {
            "name": "Bad Uploader",
            "email": "onefile@example.com",
            "password": "password123",
            "confirm_password": "password123",
            "street": "10 Oak St",
            "zip_code": "94601",
            "zip_plus4": "4321",
            "documents": [make_png_upload("only.png")],
        },
    )
    assert one_file_res.status_code == 400
    assert not Account.objects.filter(email="onefile@example.com").exists()

    # Corrupt bytes rejected and staged files cleaned up
    bad_upload = SimpleUploadedFile("fake.png", b"not-a-real-png", content_type="image/png")
    corrupt_res = client.post(
        "/register",
        {
            "name": "Bad Bytes",
            "email": "badbytes@example.com",
            "password": "password123",
            "confirm_password": "password123",
            "street": "10 Oak St",
            "zip_code": "94601",
            "zip_plus4": "4321",
            "documents": [make_png_upload("ok.png"), bad_upload],
        },
    )
    assert corrupt_res.status_code == 400
    assert not Account.objects.filter(email="badbytes@example.com").exists()
    assert list(settings.PRIVATE_DOCUMENTS_DIR.iterdir()) == []

    # Valid registration with ZIP+4 covered auto-assigns precinct
    ok_res = client.post(
        "/register",
        {
            "name": "Jane Voter",
            "email": "jane@example.com",
            "password": "password123",
            "confirm_password": "password123",
            "phone": "5552223333",
            "carrier": "AT_T",
            "dob": "1995-07-04",
            "street": "200 Civic Way",
            "city_id": str(city.city_id),
            "zip_code": "94601",
            "zip_plus4": "4321",
            "documents": [make_png_upload("front.png"), make_png_upload("back.png")],
        },
    )
    assert ok_res.status_code == 302
    assert ok_res.headers["Location"] == "/login_form.html"

    voter = Account.objects.get(email="jane@example.com")
    assert voter.role == AccountRole.VOTER
    assert voter.account_status == AccountStatus.PENDING
    assert voter.precinct_id == precinct.precinct_id
    assert Address.objects.filter(user=voter, zip_code="94601", zip_plus4="4321").exists()
    req = ProfileRequest.objects.get(applicant=voter, request_status=RequestStatus.PENDING)
    assert IdentificationEvidence.objects.filter(request=req, document_type="image/png").count() == 2
    assert AuditEvent.objects.filter(
        action=AuditAction.ACCOUNT_CREATED, affected_user_id=voter.user_id
    ).exists()


def test_profile_review_document_headers_approve_deny_and_conflict(client: Client) -> None:
    admin = _make_account("admin@example.com", role=AccountRole.ADMINISTRATOR)
    voter_other = _make_account("other@example.com", role=AccountRole.VOTER)
    applicant1 = _register_pending_voter(email="app1@example.com", phone="5550001111")
    applicant2 = _register_pending_voter(email="app2@example.com", phone="5550002222")
    req1 = ProfileRequest.objects.get(applicant=applicant1)
    req2 = ProfileRequest.objects.get(applicant=applicant2)
    evidence1 = req1.evidences.order_by("evidence_id").first()
    assert evidence1 is not None

    client.force_login(voter_other)
    assert client.get(f"/requests/review?request_id={req1.request_id}").status_code == 403

    client.force_login(admin)
    review_res = client.get(f"/requests/review?request_id={req1.request_id}")
    assert review_res.status_code == 200

    doc_res = client.get(
        f"/requests/document?request_id={req1.request_id}&evidence_id={evidence1.evidence_id}"
    )
    assert doc_res.status_code == 200
    assert doc_res["Content-Type"] == "image/png"
    assert doc_res["Content-Security-Policy"] == "sandbox"
    assert doc_res["X-Content-Type-Options"] == "nosniff"
    assert doc_res["Cache-Control"] == "no-store"
    assert doc_res["Content-Disposition"] == "inline"

    approve_res = client.post(
        "/requests/decision",
        {"request_id": req1.request_id, "decision": "Approve"},
    )
    assert approve_res.status_code == 200
    req1.refresh_from_db()
    applicant1.refresh_from_db()
    evidence1.refresh_from_db()
    assert req1.request_status == RequestStatus.APPROVED
    assert applicant1.account_status == AccountStatus.APPROVED
    assert evidence1.verification_result == "Verified"
    assert AuditEvent.objects.filter(
        action=AuditAction.APPROVAL, request_id=req1.request_id
    ).exists()

    conflict_res = client.post(
        "/requests/decision",
        {"request_id": req1.request_id, "decision": "Deny", "notes": "Too late"},
    )
    assert conflict_res.status_code == 409

    deny_res = client.post(
        "/requests/decision",
        {"request_id": req2.request_id, "decision": "Deny", "notes": "Illegible ID"},
    )
    assert deny_res.status_code == 200
    req2.refresh_from_db()
    applicant2.refresh_from_db()
    assert req2.request_status == RequestStatus.DENIED
    assert req2.decision_notes == "Illegible ID"
    assert applicant2.account_status == AccountStatus.DENIED
    assert AuditEvent.objects.filter(
        action=AuditAction.DENIAL, request_id=req2.request_id
    ).exists()
    assert (
        client.post(
            "/requests/decision",
            {"request_id": req2.request_id, "decision": "Approve"},
        ).status_code
        == 409
    )


def test_user_management_rbac_self_demotion_and_last_admin(client: Client) -> None:
    _, _, _, precinct = _make_geo()
    admin = _make_account("admin1@example.com", role=AccountRole.ADMINISTRATOR)
    admin2 = _make_account("admin2@example.com", role=AccountRole.ADMINISTRATOR)
    pm = _make_account("pm@example.com", role=AccountRole.POLL_MANAGER)
    voter = _make_account("voter1@example.com", role=AccountRole.VOTER)

    client.force_login(voter)
    assert client.get("/users").status_code == 403

    # Poll Manager restricted to Voters
    client.force_login(pm)
    assert client.get("/users").status_code == 200

    pm_create_pm = client.post(
        "/users/create",
        {
            "role": AccountRole.POLL_MANAGER,
            "name": "Blocked PM",
            "email": "blockedpm@example.com",
            "phone": "5553330001",
            "carrier": "AT_T",
            "dob": "1985-01-01",
            "address": "1 Main St",
            "zip_code": "94601",
        },
    )
    assert pm_create_pm.status_code == 403

    pm_create_voter = client.post(
        "/users/create",
        {
            "role": AccountRole.VOTER,
            "name": "Managed Voter",
            "email": "managedvoter@example.com",
            "phone": "5553330002",
            "carrier": "AT_T",
            "dob": "1988-02-02",
            "address": "2 Main St",
            "zip_code": "94601",
        },
    )
    assert pm_create_voter.status_code == 201
    managed_voter = Account.objects.get(email="managedvoter@example.com")
    assert managed_voter.must_change_password is True
    assert managed_voter.account_status == AccountStatus.APPROVED

    assert (
        client.post(
            "/users/account/role",
            {"user_id": voter.user_id, "role_name": AccountRole.POLL_MANAGER},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/users/account/status",
            {"user_id": admin.user_id, "account_status": AccountStatus.SUSPENDED},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/users/account/precinct",
            {"user_id": pm.user_id, "precinct_id": precinct.precinct_id},
        ).status_code
        == 403
    )

    # Admin user management
    client.force_login(admin)
    mail.outbox.clear()
    create_pm_res = client.post(
        "/users/create",
        {
            "role": AccountRole.POLL_MANAGER,
            "name": "Created PM",
            "email": "createdpm@example.com",
            "phone": "5553330003",
            "carrier": "VERIZON",
            "dob": "1980-06-15",
            "address": "3 Main St",
            "zip_code": "94601",
        },
    )
    assert create_pm_res.status_code == 201
    created_pm = Account.objects.get(email="createdpm@example.com")
    assert created_pm.must_change_password is True
    assert len(mail.outbox) >= 1

    # Poll Manager cannot resend credentials for another Poll Manager
    client.force_login(pm)
    assert (
        client.post("/users/account/resend", {"user_id": created_pm.user_id}).status_code
        == 403
    )

    client.force_login(admin)
    resend_res = client.post("/users/account/resend", {"user_id": created_pm.user_id})
    assert resend_res.status_code == 200
    assert AuditEvent.objects.filter(
        action=AuditAction.CREDENTIAL_REISSUED, affected_user_id=created_pm.user_id
    ).exists()

    # Non-setup account ineligible for resend
    assert client.post("/users/account/resend", {"user_id": voter.user_id}).status_code == 400

    # Role & status changes
    role_res = client.post(
        "/users/account/role",
        {"user_id": voter.user_id, "role_name": AccountRole.POLL_MANAGER},
    )
    assert role_res.status_code == 302
    voter.refresh_from_db()
    assert voter.role == AccountRole.POLL_MANAGER
    assert AuditEvent.objects.filter(
        action=AuditAction.ROLE_CHANGED, affected_user_id=voter.user_id
    ).exists()

    suspend_res = client.post(
        "/users/account/status",
        {"user_id": voter.user_id, "account_status": AccountStatus.SUSPENDED},
    )
    assert suspend_res.status_code == 302
    voter.refresh_from_db()
    assert voter.account_status == AccountStatus.SUSPENDED
    assert AuditEvent.objects.filter(
        action=AuditAction.STATUS_CHANGED, affected_user_id=voter.user_id
    ).exists()

    # Precinct assignment & unassignment for Poll Manager
    assign_res = client.post(
        "/users/account/precinct",
        {"user_id": pm.user_id, "precinct_id": precinct.precinct_id},
    )
    assert assign_res.status_code == 302
    pm.refresh_from_db()
    assert pm.precinct_id == precinct.precinct_id
    assert AuditEvent.objects.filter(
        action=AuditAction.PRECINCT_MANAGER_ASSIGNED, affected_user_id=pm.user_id
    ).exists()

    unassign_res = client.post(
        "/users/account/precinct",
        {"user_id": pm.user_id, "precinct_id": ""},
    )
    assert unassign_res.status_code == 302
    pm.refresh_from_db()
    assert pm.precinct_id is None
    assert AuditEvent.objects.filter(
        action=AuditAction.PRECINCT_MANAGER_UNASSIGNED, affected_user_id=pm.user_id
    ).exists()

    # Self-demotion & self-suspend blocked even with a second Admin present
    assert (
        client.post(
            "/users/account/role",
            {"user_id": admin.user_id, "role_name": AccountRole.VOTER},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/users/account/status",
            {"user_id": admin.user_id, "account_status": AccountStatus.SUSPENDED},
        ).status_code
        == 403
    )
    admin.refresh_from_db()
    assert admin.role == AccountRole.ADMINISTRATOR
    assert admin.account_status == AccountStatus.APPROVED

    # Demote admin2 so admin is sole remaining Administrator, then verify last-admin protection
    assert (
        client.post(
            "/users/account/role",
            {"user_id": admin2.user_id, "role_name": AccountRole.VOTER},
        ).status_code
        == 302
    )
    assert (
        client.post(
            "/users/account/role",
            {"user_id": admin.user_id, "role_name": AccountRole.POLL_MANAGER},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/users/account/status",
            {"user_id": admin.user_id, "account_status": AccountStatus.SUSPENDED},
        ).status_code
        == 403
    )
    assert (
        Account.objects.filter(
            role=AccountRole.ADMINISTRATOR,
            account_status=AccountStatus.APPROVED,
            must_change_password=False,
        ).count()
        == 1
    )


def test_voter_directory_role_fields_and_search_audit_deduplication(
    client: Client,
) -> None:
    _, _, city, precinct = _make_geo()
    admin = _make_account("dir_admin@example.com", role=AccountRole.ADMINISTRATOR)
    pm = _make_account("dir_pm@example.com", role=AccountRole.POLL_MANAGER)
    voter = _make_account(
        "alice.voter@example.com",
        role=AccountRole.VOTER,
        name="Alice Voter",
        phone="5551234567",
        carrier="AT_T",
        dob=date(1990, 5, 15),
        precinct=precinct,
    )
    Address.objects.create(
        user=voter,
        city=city,
        street="742 Evergreen Terrace",
        zip_code="94601",
        zip_plus4="0001",
    )
    req = ProfileRequest.objects.create(
        applicant=voter, request_status=RequestStatus.APPROVED
    )
    secret_doc_ref = "a" * 64
    IdentificationEvidence.objects.create(
        request=req,
        document_type="image/png",
        document_reference=secret_doc_ref,
    )

    client.force_login(voter)
    assert client.get("/voters").status_code == 403

    # Search audit deduplication within 30 minutes
    client.force_login(admin)
    assert client.get("/voters", {"name": "Alice"}).status_code == 200
    assert client.get("/voters", {"name": "Alice"}).status_code == 200
    assert (
        AuditEvent.objects.filter(
            actor_user_id=admin.user_id, action=AuditAction.VOTER_SEARCH
        ).count()
        == 1
    )

    assert client.get("/voters", {"name": "Bob"}).status_code == 200
    assert (
        AuditEvent.objects.filter(
            actor_user_id=admin.user_id, action=AuditAction.VOTER_SEARCH
        ).count()
        == 2
    )

    # Admin profile sees DOB, email, phone, carrier, and never ID evidence
    admin_prof = client.get(f"/voters/profile?user_id={voter.user_id}")
    assert admin_prof.status_code == 200
    admin_html = admin_prof.content.decode("utf-8")
    assert "Alice Voter" in admin_html
    assert "1990-05-15" in admin_html
    assert "alice.voter@example.com" in admin_html
    assert "(555) 123-4567" in admin_html
    assert "AT_T" in admin_html
    assert secret_doc_ref not in admin_html

    # Poll Manager has separate search audit bucket and restricted profile fields
    client.force_login(pm)
    assert client.get("/voters", {"name": "Alice"}).status_code == 200
    assert (
        AuditEvent.objects.filter(
            actor_user_id=pm.user_id, action=AuditAction.VOTER_SEARCH
        ).count()
        == 1
    )

    pm_prof = client.get(f"/voters/profile?user_id={voter.user_id}")
    assert pm_prof.status_code == 200
    pm_html = pm_prof.content.decode("utf-8")
    assert "Alice Voter" in pm_html
    assert "742 Evergreen Terrace" in pm_html
    assert "Alameda" in pm_html
    assert "Precinct 1" in pm_html
    assert "1990-05-15" not in pm_html
    assert "alice.voter@example.com" not in pm_html
    assert "(555) 123-4567" not in pm_html
    assert "AT_T" not in pm_html
    assert secret_doc_ref not in pm_html


def test_audit_event_append_only_raises_on_update_and_delete() -> None:
    event = AuditEvent.log(
        action=AuditAction.ACCOUNT_CREATED,
        actor_user_id=0,
        affected_user_id=1,
        table_name="account",
        row_id=1,
    )

    event.action = "tampered"
    with pytest.raises(ValueError, match="append-only"):
        event.save()

    with pytest.raises(ValueError, match="append-only"):
        event.delete()

    with pytest.raises(ValueError, match="append-only"):
        AuditEvent.objects.filter(pk=event.pk).update(action="tampered")

    with pytest.raises(ValueError, match="append-only"):
        AuditEvent.objects.filter(pk=event.pk).delete()
