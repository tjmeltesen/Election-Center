"""Authorized review display queries, separate from table persistence."""

from dataclasses import dataclass, field
from datetime import date, datetime

from sqlmodel import col, select

from models.dbservice import DBService
from models.reviews.identification_evidence import Evidence, IdentificationEvidence
from models.reviews.profile_request import ProfileRequest
from models.users.account import Account
from models.users.address import Address
from models.users.role import Role
from models.users.user import User


@dataclass
class ReviewDetails:
    """Read-only joined request details for authorized display and document access."""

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


def get_review(request_id: int) -> ReviewDetails | None:
    """Load safe request details and their evidence after caller authorization."""
    if request_id <= 0:
        raise ValueError("Select an existing request.")
    query = (
        select(  # type: ignore[call-overload]
            col(ProfileRequest.request_id),
            col(ProfileRequest.applicant_user_id),
            col(ProfileRequest.request_status),
            col(ProfileRequest.submitted_at),
            col(Account.account_status),
            col(Role.role_name),
            col(User.name),
            col(User.email),
            col(User.phone),
            col(User.dob),
            col(Address.street),
            col(Address.zip_code),
        )
        .select_from(ProfileRequest)
        .join(ProfileRequest.applicant)
        .join(Account.role)
        .join(Account.user)
        .outerjoin(Account.address)
        .where(col(ProfileRequest.request_id) == request_id)
    )
    with DBService.transaction():
        row = DBService.execute(query).first()
        if row is None:
            return None
        documents = DBService.execute(
            select(
                col(IdentificationEvidence.evidence_id),
                col(IdentificationEvidence.document_type),
                col(IdentificationEvidence.document_reference),
            )
            .where(col(IdentificationEvidence.request_id) == request_id)
            .order_by(col(IdentificationEvidence.evidence_id))
        ).all()
        return ReviewDetails(
            **row._mapping, evidence=[Evidence(**item._mapping) for item in documents]
        )
