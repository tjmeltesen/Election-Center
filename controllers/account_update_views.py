"""Typed account-creation and password-setup page state."""

from dataclasses import asdict, dataclass, field
from html import escape
from http import HTTPStatus

from controllers.base.rendering import render_page, template
from controllers.base.response import Response
from controllers.base.navigation import account_navigation
from models.account_creation import AccountCreationResult
from models.addressdata import AddressData
from models.userdata import UserData
from services.external.messaging.components.base import Carrier
from services.security.hashing import generate_csrf_token
from services.security.submissionValidation import ALLOWED_ROLES
from services.security.session import get_session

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


def message_response(message: str, status: HTTPStatus) -> Response:
    return render_page(
        "common/message.html",
        status=status,
        title=escape(status.phrase),
        heading=escape(status.phrase),
        message=escape(message),
    )


@dataclass
class AccountUpdateInput:
    name: str = ""
    email: str = ""
    phone: str = ""
    carrier: str = ""
    dob: str = ""
    address: str = ""
    zip_code: str = ""
    password: str = ""


@dataclass
class AccountUpdateView:
    session_token: str
    account: AccountUpdateInput = field(default_factory=AccountUpdateInput)
    errors: dict[str, str] = field(default_factory=dict)

    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        sessiondict = get_session(self.session_token)
        if sessiondict is None:
            return message_response("Sign in to continue.", HTTPStatus.UNAUTHORIZED)
        user = UserData.get_by_id(sessiondict["user_id"])
        if user is None:
            return message_response("Account not found.", HTTPStatus.NOT_FOUND)
        address = AddressData.get_by_user_id(sessiondict["user_id"])

        values = {name: escape(str(value)) for name, value in asdict(user).items()}
        values["address"] = escape(address.street if address else "")
        values["zip_code"] = escape((address.zip_code or "") if address else "")
        errors = {f"{name}_error": escape(self.errors.get(name, "")) for name in values}
        error_template = template("account_creation/error.html")
        error_summary = "".join(
            error_template.substitute(message=escape(message))
            for message in self.errors.values()
        )
        return render_page(
            "account_settings.html",
            navigation=account_navigation("users", "Voter"),
            status=status,
            csrf_token=escape(
                generate_csrf_token(self.session_token, "/account_settings")
            ),
            carrier_options=_selection_options(
                set(Carrier.__members__), user.carrier or ""
            ),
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
