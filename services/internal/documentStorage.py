"""Private local evidence storage; opaque references do not imply encryption."""

from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
import re
import secrets
import warnings

from PIL import Image
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from services.logger import get_logger

MAX_DOCUMENT_BYTES = 5 * 1024 * 1024
DOCUMENT_DIRECTORY = Path(__file__).resolve().parents[2] / "private_documents"
_REFERENCE_PATTERN = re.compile(r"[0-9a-f]{64}")
logger = get_logger(__name__)


@dataclass
class UploadedDocument:
    content: bytes = field(repr=False)
    document_type: str = ""


@dataclass
class StoredDocument:
    document_reference: str = field(repr=False)
    document_type: str


def _document_type(content: bytes) -> str:
    """Decode the document rather than trusting a name or submitted MIME type."""
    if not 0 < len(content) <= MAX_DOCUMENT_BYTES:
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
    directory = DOCUMENT_DIRECTORY.resolve()
    path = (directory / reference).resolve()
    if not path.is_relative_to(directory):
        raise ValueError("Invalid document reference.")
    return path


def stage_documents(documents: list[UploadedDocument]) -> list[StoredDocument]:
    """Validate both files before writing; remove partial writes on failure."""
    if len(documents) != 2:
        raise ValueError("Upload exactly two identification documents.")
    formats = [_document_type(document.content) for document in documents]
    DOCUMENT_DIRECTORY.mkdir(parents=True, exist_ok=True)
    stored: list[StoredDocument] = []
    try:
        for document, document_type in zip(documents, formats):
            reference = secrets.token_hex(32)
            path = _document_path(reference)
            with path.open("xb") as output:
                stored.append(StoredDocument(reference, document_type))
                output.write(document.content)
    except Exception:
        remove_documents(stored)
        raise
    return stored


def read_document(reference: str, document_type: str) -> bytes:
    """Read bounded private evidence and reject missing or unreadable formats."""
    with _document_path(reference).open("rb") as source:
        content = source.read(MAX_DOCUMENT_BYTES + 1)
    if _document_type(content) != document_type:
        raise ValueError("Stored document format does not match its evidence record.")
    return content


def remove_documents(documents: list[StoredDocument]) -> None:
    """Best-effort cleanup without masking the registration failure."""
    for document in documents:
        try:
            _document_path(document.document_reference).unlink(missing_ok=True)
        except OSError:
            logger.exception(
                "Document cleanup failed: preserving original operation outcome"
            )
