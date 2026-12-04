"""Shared escaped link, select-option, and plain-message template rendering."""

from html import escape
from http import HTTPStatus

from controllers.base.rendering import render_page, template
from controllers.base.response import Response


def select_options(
    choices: set[str],
    selected: str,
    empty_label: str,
    *,
    preserve_selected: bool = False,
) -> str:
    """Render selectable values, optionally retaining an invalid submitted value."""
    options = [("", empty_label)] + [(value, value) for value in sorted(choices)]
    if preserve_selected and selected and selected not in choices:
        options.append((selected, selected))
    option = template("user_management/option.html")
    return "".join(
        option.substitute(
            value=escape(value),
            label=escape(label),
            selected=" selected" if value == selected else "",
        )
        for value, label in options
    )


def navigation_link(element_id: str, label: str, url: str) -> str:
    """Render an optional navigation link from plain text and a URL."""
    if not url:
        return ""
    return template("user_management/link.html").substitute(
        element_id=escape(element_id), label=escape(label), url=escape(url)
    )


def message_response(message: str, status: HTTPStatus) -> Response:
    return render_page(
        "common/message.html",
        status=status,
        title=escape(status.phrase),
        heading=escape(status.phrase),
        message=escape(message),
    )
