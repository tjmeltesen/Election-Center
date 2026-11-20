"""Protected Voter application review, evidence reads and final decisions."""

from html import escape
from http import HTTPStatus

from controllers.base.rendering import render_page, template
from controllers.base.response import Response
from models.profile_review import ReviewRequest, get_review
from services.internal.documentStorage import read_document
from services.internal.profileReviewService import decide_request
from services.logger import get_logger
from services.security import session
from services.security.rbac import check_permission

logger = get_logger(__name__)
REVIEWER_ROLES = {"Administrator", "Poll Manager"}
DOCUMENT_CONTENT_TYPES = {
    "application/pdf": "application/pdf",
    "image/jpeg": "image/jpeg",
    "image/png": "image/png",
}


def _message(status: HTTPStatus, message: str) -> Response:
    return render_page(
        "common/message.html",
        status=status,
        title="Application review",
        heading="Application review",
        message=escape(message),
    )


def _authorize(session_token: str | None) -> Response | None:
    try:
        reviewer = session.get_session(session_token)
    except Exception:
        logger.exception("Review session unavailable")
        return _message(
            HTTPStatus.SERVICE_UNAVAILABLE, "Review temporarily unavailable."
        )
    denial = check_permission(
        reviewer["role_name"] if reviewer else None, REVIEWER_ROLES
    )
    if denial is not None:
        denial.headers = {**(denial.headers or {}), "Cache-Control": "no-store"}
    return denial


def _parse_request_id(request_id: str) -> int:
    if not request_id.isascii() or not request_id.isdecimal() or int(request_id) <= 0:
        raise ValueError("Select a valid request.")
    return int(request_id)


def _load_request(request_id: str) -> ReviewRequest | None:
    request = get_review(_parse_request_id(request_id))
    if request is not None and (
        request.role_name != "Voter"
        or request.request_status != "Pending"
        or request.account_status != "Pending"
    ):
        raise ValueError("Only Pending Voter applications can be reviewed.")
    return request


def review_request(
    *,
    request_id: str = "",
    session_token: str | None = None,
) -> Response:
    denial = _authorize(session_token)
    if denial is not None:
        return denial
    try:
        request = _load_request(request_id)
        if request is None:
            logger.warning(
                "Application review rejected: status=404 reason=application_not_found"
            )
            return _message(HTTPStatus.NOT_FOUND, "Application not found.")
        return _render_review(request)
    except ValueError as error:
        logger.warning(
            "Application review rejected: status=409 reason=invalid_request_or_state",
            exc_info=True,
        )
        return _message(HTTPStatus.CONFLICT, str(error))
    except Exception:
        logger.exception("Review unavailable")
        return _message(
            HTTPStatus.SERVICE_UNAVAILABLE, "Review temporarily unavailable."
        )


def _render_review(request: ReviewRequest) -> Response:
    document_template = template("profile_review/document.html")
    documents: list[str] = []
    usable = len(request.evidence) == 2
    for number, evidence in enumerate(request.evidence, 1):
        try:
            read_document(evidence.document_reference, evidence.document_type)
            document = template("profile_review/link.html").substitute(
                request_id=request.request_id,
                evidence_id=evidence.evidence_id,
                number=number,
                document_type=escape(evidence.document_type),
            )
        except (OSError, ValueError):
            logger.exception(
                "Evidence read failed: request_id=%s evidence_id=%s",
                request.request_id,
                evidence.evidence_id,
            )
            usable = False
            document = escape(f"Document {number} is missing or unreadable.")
        documents.append(document_template.substitute(document=document))
    return render_page(
        "profile_review.html",
        request_id=request.request_id,
        name=escape(request.name),
        email=escape(request.email),
        phone=escape(request.phone or "Not provided"),
        dob=escape(str(request.dob or "Not provided")),
        street=escape(request.street or "Not provided"),
        zip_code=escape(request.zip_code or "Not provided"),
        documents="".join(documents),
        approve_disabled="" if usable else "disabled",
        evidence_message=(
            "Both documents are available. Approve verifies both documents."
            if usable
            else "Two readable documents are required for approval. You may deny or leave Pending."
        ),
    )


def review_document(
    *,
    request_id: str = "",
    evidence_id: str = "",
    session_token: str | None = None,
) -> Response:
    denial = _authorize(session_token)
    if denial is not None:
        return denial
    try:
        request = _load_request(request_id)
        evidence = (
            next(
                (
                    item
                    for item in request.evidence
                    if str(item.evidence_id) == evidence_id
                ),
                None,
            )
            if request is not None
            else None
        )
        if evidence is None:
            logger.warning(
                "Document request rejected: status=404 reason=evidence_not_found"
            )
            return _message(HTTPStatus.NOT_FOUND, "Document not found.")
        content = read_document(evidence.document_reference, evidence.document_type)
        return Response(
            body=content,
            headers={
                "Content-Type": DOCUMENT_CONTENT_TYPES[evidence.document_type],
                "Content-Disposition": "inline",
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox",
            },
        )
    except (OSError, ValueError, KeyError):
        logger.exception("Document read failed: returning status=404")
        return _message(HTTPStatus.NOT_FOUND, "Document is missing or unreadable.")
    except Exception:
        logger.exception("Document unavailable")
        return _message(
            HTTPStatus.SERVICE_UNAVAILABLE, "Document temporarily unavailable."
        )


def submit_decision(
    *,
    request_id: str = "",
    decision: str = "",
    notes: str = "",
    session_token: str | None = None,
    **kwargs: object,
) -> Response:
    denial = _authorize(session_token)
    if denial is not None:
        return denial
    if decision not in {"Approve", "Deny"}:
        logger.warning(
            "Decision rejected: status=400 field=decision reason=expected_approve_or_deny"
        )
        return _message(HTTPStatus.BAD_REQUEST, "Select Approve or Deny.")
    try:
        parsed_request_id = _parse_request_id(request_id)
    except ValueError:
        logger.warning(
            "Decision rejected: status=400 field=request_id reason=invalid_request_id"
        )
        return _message(HTTPStatus.BAD_REQUEST, "Select a valid request.")
    try:
        decide_request(parsed_request_id, decision, notes, session_token)
    except PermissionError:
        logger.warning("Decision rejected: status=403 reason=reviewer_not_authorized")
        return _message(HTTPStatus.FORBIDDEN, "Access denied for this application.")
    except ValueError as error:
        logger.warning(
            "Decision rejected: status=409 reason=invalid_request_state_or_evidence",
            exc_info=True,
        )
        return _message(HTTPStatus.CONFLICT, str(error))
    except Exception:
        logger.exception("Decision failed")
        return _message(
            HTTPStatus.SERVICE_UNAVAILABLE,
            "Decision could not be saved. Please try again.",
        )
    return _message(
        HTTPStatus.OK,
        f"Application {'approved' if decision == 'Approve' else 'denied'}.",
    )
