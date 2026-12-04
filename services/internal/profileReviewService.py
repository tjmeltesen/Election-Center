"""Voter decisions with one best-effort notification after saving."""

from pathlib import Path
from string import Template

from models.auditing.audit import Audit, notify_after_commit
from models.auditing.audit_action import AuditAction
from models.dbservice import DBService
from models.reviews import ProfileRequest, ReviewConflict, ReviewDetails, get_review
from services.external import Email, GmailService
from services.internal.documentStorage import read_document
from services.logger import get_logger

logger = get_logger(__name__)

_DECISIONS = {"Approve": "Approved", "Deny": "Denied"}
_NOTIFICATION_DIR = Path(__file__).resolve().parents[2] / "views" / "notifications"


def decide_request(
    request_id: int,
    decision: str,
    notes: str,
    session_token: str | None,
) -> None:
    """Authorize, persist the complete decision, then attempt its email once."""
    if decision not in _DECISIONS:
        raise ValueError("Select Approve or Deny.")
    denial_notes = notes.strip() if decision == "Deny" else ""
    reviewer_id = Audit.resolve_actor(
        session_token, allowed_roles=("Administrator", "Poll Manager")
    )
    with DBService.transaction():
        details = get_review(request_id)
        _require_pending_voter(details)
        assert details is not None
        if decision == "Approve":
            _require_usable_evidence(details)
        request = ProfileRequest.get_by_id(request_id)
        if request is None:
            raise ValueError("Request not found.")
        request.update(
            request_status=_DECISIONS[decision],
            reviewer_user_id=reviewer_id,
            decision_notes=denial_notes,
        )
        Audit.create(
            actor_user_id=reviewer_id,
            affected_user_id=details.applicant_user_id,
            action=(
                AuditAction.APPROVAL if decision == "Approve" else AuditAction.DENIAL
            ),
            request_id=request.request_id,
        )
        notify_after_commit(
            lambda: GmailService().send_email(
                _decision_email(details.email, decision, denial_notes)
            ),
            [details.applicant_user_id],
        )


def _require_pending_voter(request: ReviewDetails | None) -> None:
    if request is None:
        raise ValueError("Request not found.")
    if request.role_name != "Voter":
        raise PermissionError("Only Voter applications may be decided.")
    if request.request_status != "Pending" or request.account_status != "Pending":
        raise ReviewConflict("This request has already been processed.")


def _require_usable_evidence(request: ReviewDetails) -> None:
    if len(request.evidence) != 2:
        raise ValueError("Approval requires exactly two usable documents.")
    try:
        for document in request.evidence:
            read_document(document.document_reference, document.document_type)
    except (OSError, ValueError):
        logger.exception(
            "Approval evidence read failed: request_id=%s", request.request_id
        )
        raise ValueError("Approval requires exactly two usable documents.") from None


def _decision_email(email: str, decision: str, denial_notes: str) -> Email:
    filename = "profile_approved.txt" if decision == "Approve" else "profile_denied.txt"
    reason = f"\nReason: {denial_notes}\n" if denial_notes else ""
    body = Template((_NOTIFICATION_DIR / filename).read_text(encoding="utf-8"))
    return Email.build_email(
        to=email,
        subject=f"Your Voter application has been {_DECISIONS[decision].lower()}",
        body=body.substitute(reason=reason),
    )
