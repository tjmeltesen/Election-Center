"""Private local evidence storage with magic-byte and structure validation."""

from __future__ import annotations

import logging
import re
import secrets
import warnings
from collections.abc import Sequence
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

from django.conf import settings
from PIL import Image
from pypdf import PdfReader
from pypdf.errors import PyPdfError

logger = logging.getLogger(__name__)
_REFERENCE_PATTERN = re.compile(r"[0-9a-f]{64}")


@dataclass
class UploadedDocument:
    """In-memory uploaded document bytes before validation and staging."""

    content: bytes = field(repr=False)
    document_type: str = ""


@dataclass
class StoredDocument:
    """Reference and verified MIME type of a persisted private document."""

    document_reference: str = field(repr=False)
    document_type: str


def _max_bytes() -> int:
    return int(getattr(settings, "MAX_DOCUMENT_BYTES", 5 * 1024 * 1024))


def _documents_dir() -> Path:
    return Path(settings.PRIVATE_DOCUMENTS_DIR)


def _extract_bytes(document: UploadedDocument | bytes | Any) -> bytes:
    if isinstance(document, UploadedDocument):
        return document.content
    if isinstance(document, (bytes, bytearray)):
        return bytes(document)
    if hasattr(document, "read"):
        if hasattr(document, "seek"):
            document.seek(0)
        data = document.read(_max_bytes() + 1)
        return bytes(data) if isinstance(data, (bytes, bytearray)) else b""
    raise ValueError("Upload readable PDF, JPEG, or PNG documents.")


def detect_document_type(content: bytes) -> str:
    """Decode and validate document magic/structure rather than trusting MIME/filename."""
    max_bytes = _max_bytes()
    if not 0 < len(content) <= max_bytes:
        raise ValueError("Each document must be nonempty and at most 5 MB.")
    if content.startswith(b"%PDF-"):
        try:
            reader = PdfReader(BytesIO(content), strict=True)
            if reader.is_encrypted or not reader.pages:
                raise ValueError("Upload a readable PDF without a password.")
            for page in reader.pages:
                page.get_contents()
        except (PyPdfError, ValueError, KeyError, TypeError) as error:
            raise ValueError("Upload a readable PDF without a password.") from error
        return "application/pdf"
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(content), formats=["JPEG", "PNG"]) as image:
                document_type = "image/jpeg" if image.format == "JPEG" else "image/png"
                image.verify()
            with Image.open(BytesIO(content), formats=["JPEG", "PNG"]) as image:
                image.load()
    except (
        OSError,
        ValueError,
        SyntaxError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as error:
        raise ValueError("Upload readable PDF, JPEG, or PNG documents.") from error
    return document_type


def _document_path(reference: str) -> Path:
    if _REFERENCE_PATTERN.fullmatch(reference) is None:
        raise ValueError("Invalid document reference.")
    directory = _documents_dir().resolve()
    path = (directory / reference).resolve()
    if not path.is_relative_to(directory):
        raise ValueError("Invalid document reference.")
    return path


def stage_documents(
    documents: Sequence[UploadedDocument | bytes | Any],
) -> list[StoredDocument]:
    """Validate both documents before writing; remove partial writes on failure."""
    if len(documents) != 2:
        raise ValueError("Upload exactly two identification documents.")
    payloads = [_extract_bytes(doc) for doc in documents]
    formats = [detect_document_type(payload) for payload in payloads]
    _documents_dir().mkdir(parents=True, exist_ok=True)
    stored: list[StoredDocument] = []
    try:
        for payload, document_type in zip(payloads, formats):
            reference = secrets.token_hex(32)
            path = _document_path(reference)
            with path.open("xb") as output:
                stored.append(StoredDocument(reference, document_type))
                output.write(payload)
    except Exception:
        remove_documents(stored)
        raise
    return stored


def read_document(reference: str, document_type: str) -> bytes:
    """Read bounded private evidence and verify its stored format matches."""
    with _document_path(reference).open("rb") as source:
        content = source.read(_max_bytes() + 1)
    if detect_document_type(content) != document_type:
        raise ValueError("Stored document format does not match its evidence record.")
    return content


def remove_documents(documents: Sequence[StoredDocument | str]) -> None:
    """Best-effort cleanup without masking the primary operation outcome."""
    for document in documents:
        ref = (
            document.document_reference
            if isinstance(document, StoredDocument)
            else str(document)
        )
        try:
            _document_path(ref).unlink(missing_ok=True)
        except (OSError, ValueError):
            logger.warning("Document cleanup failed for reference=%s", ref)
