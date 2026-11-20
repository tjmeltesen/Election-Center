"""Safe application details and evidence reads through the shared DBService."""

from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from models.sessiondata import SessionData
from models.dbservice import DBService

_REVIEW_SELECT = (
    "SELECT pr.request_id, pr.applicant_user_id, pr.request_status, pr.submitted_at, "
    "a.account_status, r.role_name, ur.name, ur.email, ur.phone, ur.dob, "
    "ad.street, ad.zip AS zip_code FROM profile_request AS pr "
    "JOIN account AS a ON a.user_id = pr.applicant_user_id "
    "JOIN role AS r ON r.role_id = a.role_id "
    "JOIN user_record AS ur ON ur.user_id = a.user_id "
    "LEFT JOIN address AS ad ON ad.user_id = a.user_id "
    "WHERE pr.request_id = %s"
)


@dataclass
class Evidence:
    evidence_id: int
    document_type: str
    document_reference: str = field(repr=False)


@dataclass
class ReviewRequest:
    request_id: int
    applicant_user_id: int
    request_status: str
    submitted_at: datetime
    account_status: str
    role_name: str
    name: str
    email: str
    phone: str | None
    dob: date | None
    street: str | None
    zip_code: str | None
    evidence: list[Evidence] = field(default_factory=list)

    @staticmethod
    def create(applicant_user_id: int) -> int:
        """Create the unique pending application for an account."""
        if applicant_user_id <= 0:
            raise ValueError("An existing account is required")
        DBService.execute(
            "INSERT INTO profile_request (applicant_user_id, request_status) VALUES (%s, %s)",
            (applicant_user_id, "Pending"),
        )
        saved = DBService.get_row(
            "SELECT request_id FROM profile_request WHERE applicant_user_id = %s",
            (applicant_user_id,),
        )
        if saved is None:
            raise RuntimeError("Application creation returned no request")
        return int(saved["request_id"])

    def update(self, status: str, reviewer_user_id: int, notes: str = "") -> None:
        """Save a first decision for a pending Voter and revoke its sessions."""
        if status not in {"Approved", "Denied"}:
            raise ValueError("Select Approved or Denied.")
        reviewed_at = datetime.now(timezone.utc).replace(tzinfo=None)
        changed = DBService.execute(
            "UPDATE profile_request AS pr JOIN account AS a "
            "ON a.user_id = pr.applicant_user_id "
            "JOIN role AS r ON r.role_id = a.role_id "
            "SET pr.request_status = %s, pr.reviewer_user_id = %s, "
            "pr.reviewed_at = %s, pr.decision_notes = %s, a.account_status = %s "
            "WHERE pr.request_id = %s AND pr.request_status = 'Pending' "
            "AND a.account_status = 'Pending' AND r.role_name = 'Voter'",
            (
                status,
                reviewer_user_id,
                reviewed_at,
                notes or None,
                status,
                self.request_id,
            ),
        )
        if changed != 2:
            raise ReviewConflict(
                "This request has already been processed or is no longer Pending."
            )
        if status == "Approved":
            DBService.execute(
                "UPDATE identification_evidence SET verification_result = 'Verified', "
                "verified_by_user_id = %s, verified_at = %s WHERE request_id = %s",
                (reviewer_user_id, reviewed_at, self.request_id),
            )
        SessionData(user_id=self.applicant_user_id).update()
        self.request_status = self.account_status = status


class ReviewConflict(ValueError):
    """The application is no longer eligible for a first decision."""


def get_review(request_id: int) -> ReviewRequest | None:
    """Load safe request details and their evidence after caller authorization."""
    if request_id <= 0:
        raise ValueError("Select an existing request.")
    row = DBService.get_row(_REVIEW_SELECT, (request_id,))
    if row is None:
        return None
    evidence = DBService.get_rows(
        "SELECT evidence_id, document_type, document_reference "
        "FROM identification_evidence WHERE request_id = %s ORDER BY evidence_id",
        (request_id,),
    )
    return ReviewRequest(**row, evidence=[Evidence(**item) for item in evidence])
