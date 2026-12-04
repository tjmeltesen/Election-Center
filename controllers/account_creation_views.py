"""Typed account-creation and password-setup page state."""

from dataclasses import dataclass, field
from html import escape
from http import HTTPStatus

from controllers.base.navigation import account_navigation
from controllers.base.rendering import render_page, template
from controllers.base.response import Response
from controllers.base.view_helpers import message_response
from services.external.messaging.components.base import Carrier
from services.internal.accountService import AccountCreationResult
from services.security.submissionValidation import ALLOWED_ROLES

_NOTIFICATION_MESSAGES = {
    "sent": "Temporary-password email submitted to the mail service. The owner must change the password before using the account.",
    "failed": "Temporary-password email could not be sent. The account is saved. Resend is available.",
    "superseded": "Credentials have already changed. No email containing an older temporary password was sent.",
}


def _selection_options(choices: set[str], selected: str) -> str:
    option = template("account_creation/option.html")
    return "".join(
        option.substitute(
            value=escape(value),
            label=escape(value.replace("_", " ").title()),
            selected=" selected" if selected == value else "",
        )
        for value in sorted(choices)
    )


def resend_form(user_id: int, csrf_token: str) -> str:
    return template("account_creation/resend.html").substitute(
        user_id=user_id, csrf_token=escape(csrf_token)
    )


@dataclass
class AccountCreationView:
    csrf_token: str
    account: dict[str, object] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)

    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        values = {
            name: escape(value) if isinstance(value, str) else ""
            for name in (
                "name",
                "email",
                "phone",
                "carrier",
                "dob",
                "address",
                "zip_code",
                "role_name",
            )
            for value in [self.account.get(name, "")]
        }
        errors = {f"{name}_error": escape(self.errors.get(name, "")) for name in values}
        error_template = template("account_creation/error.html")
        error_summary = "".join(
            error_template.substitute(message=escape(message))
            for message in self.errors.values()
        )
        return render_page(
            "account_creation/form.html",
            navigation=account_navigation("users", "Administrator"),
            status=status,
            csrf_token=escape(self.csrf_token),
            carrier_options=_selection_options(
                set(Carrier.__members__), values["carrier"]
            ),
            role_options=_selection_options(ALLOWED_ROLES, values["role_name"]),
            error_summary=error_summary,
            **values,
            **errors,
        )


@dataclass
class AccountCreationResultView:
    result: AccountCreationResult
    csrf_token: str
    heading: str = "Account created"

    def render(self, status: HTTPStatus = HTTPStatus.CREATED) -> Response:
        return render_page(
            "account_creation/result.html",
            navigation=account_navigation("users", "Administrator"),
            status=status,
            title=escape(self.heading),
            user_id=self.result.user_id,
            message=escape(_NOTIFICATION_MESSAGES[self.result.notification_status]),
            resend=(
                resend_form(self.result.user_id, self.csrf_token)
                if self.result.notification_status == "failed"
                else ""
            ),
        )


@dataclass
class PasswordSetupView:
    csrf_token: str
    message: str = "Choose a new password before using your account."

    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        return render_page(
            "password_setup/form.html",
            status=status,
            csrf_token=escape(self.csrf_token),
            message=escape(self.message),
        )
