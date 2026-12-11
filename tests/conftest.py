"""Shared pytest fixtures for the Django Elections Center test suite."""

from io import BytesIO

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image


@pytest.fixture(autouse=True)
def _temp_private_docs(tmp_path, settings):
    settings.PRIVATE_DOCUMENTS_DIR = tmp_path / "private_documents"
    settings.PRIVATE_DOCUMENTS_DIR.mkdir(parents=True, exist_ok=True)
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"


def make_png_upload(name: str = "id.png") -> SimpleUploadedFile:
    buf = BytesIO()
    Image.new("RGB", (10, 10), (30, 64, 140)).save(buf, format="PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")
