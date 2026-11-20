"""Uploaded registration document parsing, separate from trusted session."""

from email import policy
from email.parser import BytesParser
from typing import Any

from services.internal.documentStorage import MAX_DOCUMENT_BYTES, UploadedDocument
from services.security.submissionValidation import normalize_submission

MAX_MULTIPART_BYTES = 2 * MAX_DOCUMENT_BYTES + 64 * 1024
_MAX_TEXT_BYTES = 16 * 1024


def parse_multipart(content_type: str, body: bytes) -> dict[str, Any]:
    """Return text fields and exactly two uploaded documents."""
    if len(body) > MAX_MULTIPART_BYTES or "\r" in content_type or "\n" in content_type:
        raise ValueError("Invalid multipart request.")
    message = BytesParser(policy=policy.default).parsebytes(
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("ascii")
        + body
    )
    if (
        message.get_content_type() != "multipart/form-data"
        or not message.is_multipart()
    ):
        raise ValueError("Use a registration form.")
    fields: dict[str, Any] = {}
    documents: list[UploadedDocument] = []
    text_bytes = 0
    parts = list(message.iter_parts())
    if message.defects or len(parts) > 32:
        raise ValueError("Invalid multipart request.")
    for part in parts:
        name = part.get_param("name", header="content-disposition")
        if (
            part.defects
            or part.is_multipart()
            or part.get_content_disposition() != "form-data"
            or not isinstance(name, str)
            or not name
        ):
            raise ValueError("Invalid multipart field.")
        content = part.get_payload(decode=True)
        if not isinstance(content, bytes):
            raise ValueError("Invalid multipart field.")
        if part.get_filename() is not None:
            if name != "documents" or len(documents) >= 2:
                raise ValueError("Upload exactly two identification documents.")
            documents.append(UploadedDocument(content, part.get_content_type()))
        else:
            text_bytes += len(content)
            if name == "documents" or name in fields or text_bytes > _MAX_TEXT_BYTES:
                raise ValueError("Invalid or duplicate registration field.")
            fields[name] = content.decode("utf-8")
    if len(documents) != 2:
        raise ValueError("Upload exactly two identification documents.")
    fields["documents"] = documents
    return normalize_submission(fields)
