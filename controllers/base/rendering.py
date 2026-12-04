"""Shared standard-library template rendering for server-side page views."""

from datetime import UTC, datetime
from functools import lru_cache
from http import HTTPStatus
from pathlib import Path
from string import Template

from controllers.base.response import Response

VIEWS_PAGES = Path(__file__).resolve().parents[2] / "views"


@lru_cache(maxsize=64)
def template(filename: str) -> Template:
    return Template((VIEWS_PAGES / filename).read_text(encoding="utf-8"))


def utc_time(value: datetime, *, seconds: bool = False) -> str:
    """Render a UTC timestamp for browser localization with a UTC fallback."""
    utc = value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
    precision = "seconds" if seconds else "minutes"
    return (
        template("common/utc_time.html")
        .substitute(
            timestamp=utc.isoformat(timespec="seconds").removesuffix("+00:00") + "Z",
            precision=precision,
            label=utc.isoformat(sep=" ", timespec=precision).removesuffix("+00:00"),
        )
        .strip()
    )


def render_page(
    filename: str,
    *,
    status: HTTPStatus = HTTPStatus.OK,
    **values: str | int,
) -> Response:
    """Fill one page document. Callers escape their plain-text values."""
    body = template(filename).substitute(values)
    return Response(
        status=status, body=body.encode("utf-8"), headers={"Cache-Control": "no-store"}
    )


def root_controller() -> bytes:
    return (VIEWS_PAGES / "test.html").read_bytes()


def not_found_controller() -> bytes:
    return (VIEWS_PAGES / "404.html").read_bytes()
