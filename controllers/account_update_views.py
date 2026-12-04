"""Account settings page state."""

from dataclasses import asdict, dataclass, field
from html import escape
from http import HTTPStatus

from controllers.account_creation_views import _selection_options
from controllers.base.navigation import account_navigation
from controllers.base.rendering import render_page, template
from controllers.base.response import Response
from controllers.base.view_helpers import message_response
from models.users.account import Account
from services.external.messaging.components.base import Carrier
from services.security.hashing import generate_csrf_token
from services.security.session import get_session


@dataclass
class AccountUpdateInput:
    name: str = ""
    email: str = ""
    phone: str = ""
    carrier: str = ""
    dob: str = ""
    address: str = ""
    zip_code: str = ""
    zip_plus4: str = ""
    password: str = field(default="", repr=False)


@dataclass
class AccountUpdateView:
    session_token: str
    account: AccountUpdateInput | None = None
    errors: dict[str, str] = field(default_factory=dict)

    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        sessiondict = get_session(self.session_token)
        if sessiondict is None:
            return message_response("Sign in to continue.", HTTPStatus.UNAUTHORIZED)
        account = Account.get_by_id(
            sessiondict["user_id"], include_address=self.account is None
        )
        if account is None or account.user is None:
            return message_response("Account not found.", HTTPStatus.NOT_FOUND)

        if self.account is None:
            user, address = account.user, account.address
            displayed = {
                name: getattr(user, name) or ""
                for name in ("name", "email", "phone", "carrier", "dob")
            }
            displayed["address"] = address.street if address else ""
            displayed["zip_code"] = (address.zip_code or "") if address else ""
            displayed["zip_plus4"] = (address.zip_plus4 or "") if address else ""
        else:
            displayed = {
                name: value
                for name, value in asdict(self.account).items()
                if name != "password"
            }
        values = {name: escape(str(value)) for name, value in displayed.items()}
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
                set(Carrier.__members__), str(displayed["carrier"])
            ),
            error_summary=error_summary,
            **values,
            **errors,
        )
