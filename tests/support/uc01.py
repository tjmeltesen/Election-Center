"""Pending applications and real temporary evidence for review scenarios."""

from datetime import datetime
from io import BytesIO
from unittest import mock

from PIL import Image
import pytest

from models.auditing.audit import Audit
from models.dbservice import DBService
from models.reviews import IdentificationEvidence, ProfileRequest
from services.external import GmailService
from services.internal import documentStorage as storage
from services.security.hashing import hash_password
from support.database import reset_test_data
from support.records import account

PASSWORD = "plan-password"
PASSWORD_HASH = hash_password(PASSWORD, bytes.fromhex("11" * 16))
ADMIN_TOKEN, POLL_TOKEN, VOTER_TOKEN = (
    "admin-reviewer",
    "poll-reviewer",
    "voter-reviewer",
)


@pytest.fixture(autouse=True)
def review_data(test_schema, tmp_path):
    """Give each test its own application states and evidence directory."""
    reset_test_data()
    image = BytesIO()
    Image.new("RGB", (2, 2), "white").save(image, format="PNG")
    with mock.patch.object(storage, "DOCUMENT_DIRECTORY", tmp_path / "evidence"):
        with DBService.transaction() as session:
            admin = account(
                session,
                name="Reviewer Administrator",
                email="admin-reviewer@example.com",
                role="Administrator",
                password_hash=PASSWORD_HASH,
                token=ADMIN_TOKEN,
            )
            account(
                session,
                name="Reviewer Poll Manager",
                email="poll-reviewer@example.com",
                role="Poll Manager",
                password_hash=PASSWORD_HASH,
                token=POLL_TOKEN,
            )
            account(
                session,
                name="Reviewer Voter",
                email="voter-reviewer@example.com",
                password_hash=PASSWORD_HASH,
                token=VOTER_TOKEN,
            )
            applications = [
                (
                    "Alice North",
                    "alice-north",
                    "Voter",
                    "Pending",
                    "Pending",
                    "2026-11-01 00:00:00",
                    "1 North Street",
                    "00501",
                ),
                (
                    "Quinn Voter",
                    "quinn-voter",
                    "Voter",
                    "Pending",
                    "Pending",
                    "2026-11-03 18:00:00",
                    "3 Quinn Street",
                    "50301",
                ),
                (
                    "Carol Administrator",
                    "carol-administrator",
                    "Administrator",
                    "Pending",
                    "Pending",
                    "2026-11-01 07:00:00",
                    "2 Carol Street",
                    "00501",
                ),
                (
                    "Processed Pat",
                    "processed-pat",
                    "Voter",
                    "Pending",
                    "Approved",
                    "2026-10-01 12:00:00",
                    None,
                    None,
                ),
                (
                    "Approve Applicant",
                    "approve-applicant",
                    "Voter",
                    "Pending",
                    "Pending",
                    "2026-10-21 12:00:00",
                    None,
                    None,
                ),
                (
                    "Deny Applicant",
                    "deny-applicant",
                    "Voter",
                    "Pending",
                    "Pending",
                    "2026-10-21 13:00:00",
                    None,
                    None,
                ),
                (
                    "Quiet Applicant",
                    "quiet-applicant",
                    "Voter",
                    "Pending",
                    "Pending",
                    "2026-10-21 14:00:00",
                    None,
                    None,
                ),
                (
                    "Closed Applicant",
                    "closed-applicant",
                    "Voter",
                    "Approved",
                    "Approved",
                    "2026-10-01 12:00:00",
                    None,
                    None,
                ),
                (
                    "Notify Applicant",
                    "notify-applicant",
                    "Voter",
                    "Pending",
                    "Pending",
                    "2026-10-21 15:00:00",
                    None,
                    None,
                ),
            ]
            for (
                name,
                email,
                role,
                status,
                request_status,
                submitted,
                street,
                postal,
            ) in applications:
                applicant = account(
                    session,
                    name=name,
                    email=f"{email}@example.com",
                    role=role,
                    status=status,
                    password_hash=PASSWORD_HASH,
                    street=street,
                    zip_code=postal,
                )
                request = ProfileRequest(
                    applicant_user_id=applicant.user_id,
                    request_status=request_status,
                    submitted_at=datetime.fromisoformat(submitted),
                )
                session.add(request)
                session.flush()
                documents = storage.stage_documents(
                    [
                        storage.UploadedDocument(content=image.getvalue())
                        for _ in range(2)
                    ]
                )
                session.add_all(
                    [
                        IdentificationEvidence(
                            request_id=request.request_id,
                            document_type=d.document_type,
                            document_reference=d.document_reference,
                        )
                        for d in documents
                    ]
                )
                if email == "closed-applicant":
                    session.add(
                        Audit(
                            actor_user_id=admin.user_id,
                            affected_user_id=applicant.user_id,
                            action="approval",
                            occurred_at=datetime.fromisoformat(submitted),
                        )
                    )
            for name, email, status in [
                ("Pending Login", "pending-login", "Pending"),
                ("Denied Login", "denied-login", "Denied"),
                ("Approved Voter", "approved-voter", "Approved"),
            ]:
                account(
                    session,
                    name=name,
                    email=f"{email}@example.com",
                    status=status,
                    password_hash=PASSWORD_HASH,
                )
        with mock.patch.object(GmailService, "send_email"):
            yield
