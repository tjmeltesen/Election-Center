"""Protected Voter application review, evidence reads and final decisions."""

from http import HTTPStatus

from controllers.base.rendering import page_response
from controllers.base.response import Response
from models.reviews import ReviewConflict, ReviewDetails, get_review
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


def _message(
    status: HTTPStatus, message: str, role: str = "", *, decision_open: bool = False
) -> Response:
    return page_response(
        "request-review",
        {
            "role": role,
            "decision_open": decision_open,
            **(
                {"message": message}
                if status < 400
                else {"errors": {"review": message}}
            ),
        },
        status=status,
    )


def _authorize(session_token: str | None) -> str | Response:
    try:
        reviewer = session.get_session(session_token)
    except Exception:
        logger.exception("Review session unavailable")
        return _message(
            HTTPStatus.SERVICE_UNAVAILABLE, "Review temporarily unavailable."
        )
    role = str(reviewer["role_name"]) if reviewer else ""
    denial = check_permission(role, REVIEWER_ROLES)
    if denial is not None:
        denial.headers = {**(denial.headers or {}), "Cache-Control": "no-store"}
        return denial
    return role


def _parse_request_id(request_id: str) -> int:
    if not request_id.isascii() or not request_id.isdecimal() or int(request_id) <= 0:
        raise ValueError("Select a valid request.")
    return int(request_id)


def _load_request(request_id: str) -> ReviewDetails | None:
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
    role = _authorize(session_token)
    if isinstance(role, Response):
        return role
    try:
        request = _load_request(request_id)
        if request is None:
            logger.warning(
                "Application review rejected: status=404 reason=application_not_found"
            )
            return _message(HTTPStatus.NOT_FOUND, "Application not found.", role)
        return _render_review(request, role)
    except ValueError as error:
        logger.warning(
            "Application review rejected: status=409 reason=invalid_request_or_state",
            exc_info=True,
        )
        return _message(HTTPStatus.CONFLICT, str(error), role)
    except Exception:
        logger.exception("Review unavailable")
        return _message(
            HTTPStatus.SERVICE_UNAVAILABLE, "Review temporarily unavailable.", role
        )


def _render_review(request: ReviewDetails, role: str = "") -> Response:
    documents = []
    usable = len(request.evidence) == 2
    for number, evidence in enumerate(request.evidence, 1):
        available = True
        try:
            read_document(evidence.document_reference, evidence.document_type)
        except (OSError, ValueError):
            logger.exception(
                "Evidence read failed: request_id=%s evidence_id=%s",
                request.request_id,
                evidence.evidence_id,
            )
            usable = available = False
        documents.append(
            {
                "number": number,
                "evidence_id": evidence.evidence_id,
                "available": available,
            }
        )
    values = {
        name: str(getattr(request, name) or "")
        for name in ("name", "email", "phone", "dob", "street", "zip_code")
    }
    return page_response(
        "request-review",
        {
            **values,
            "role": role,
            "request_id": request.request_id,
            "documents": documents,
            "can_approve": usable,
            "decision_open": True,
        },
    )


def review_document(
    *,
    request_id: str = "",
    evidence_id: str = "",
    session_token: str | None = None,
) -> Response:
    role = _authorize(session_token)
    if isinstance(role, Response):
        return role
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
            return _message(HTTPStatus.NOT_FOUND, "Document not found.", role)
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
        return _message(
            HTTPStatus.NOT_FOUND, "Document is missing or unreadable.", role
        )
    except Exception:
        logger.exception("Document unavailable")
        return _message(
            HTTPStatus.SERVICE_UNAVAILABLE, "Document temporarily unavailable.", role
        )


def submit_decision(
    *,
    request_id: str = "",
    decision: str = "",
    notes: str = "",
    session_token: str | None = None,
    **kwargs: object,
) -> Response:
    role = _authorize(session_token)
    if isinstance(role, Response):
        return role
    if decision not in {"Approve", "Deny"}:
        logger.warning(
            "Decision rejected: status=400 field=decision reason=expected_approve_or_deny"
        )
        return _message(
            HTTPStatus.BAD_REQUEST, "Select Approve or Deny.", role, decision_open=True
        )
    try:
        parsed_request_id = _parse_request_id(request_id)
    except ValueError:
        logger.warning(
            "Decision rejected: status=400 field=request_id reason=invalid_request_id"
        )
        return _message(HTTPStatus.BAD_REQUEST, "Select a valid request.", role)
    try:
        decide_request(parsed_request_id, decision, notes, session_token)
    except PermissionError:
        logger.warning("Decision rejected: status=403 reason=reviewer_not_authorized")
        return _message(
            HTTPStatus.FORBIDDEN, "Access denied for this application.", role
        )
    except ValueError as error:
        logger.warning(
            "Decision rejected: status=409 reason=invalid_request_state_or_evidence",
            exc_info=True,
        )
        return _message(
            HTTPStatus.CONFLICT,
            str(error),
            role,
            decision_open=not isinstance(error, ReviewConflict),
        )
    except Exception:
        logger.exception("Decision failed")
        return _message(
            HTTPStatus.SERVICE_UNAVAILABLE,
            "Decision could not be saved. Please try again.",
            role,
            decision_open=True,
        )
    return _message(
        HTTPStatus.OK,
        f"Application {'approved' if decision == 'Approve' else 'denied'}.",
        role,
    )
