"""Account settings JSON, excluding passwords and session credentials."""

from dataclasses import asdict, dataclass, field
from http import HTTPStatus
from controllers.base.rendering import page_response
from controllers.base.response import Response
from controllers.base.view_helpers import message_response
from models.users.account import Account
from services.external.messaging.components.base import Carrier
from services.security.hashing import generate_csrf_token
from services.security.session import get_session

PROFILE_EDIT_FIELDS = {
    "account": ("email", "phone", "carrier"),
    "address": ("address", "zip_code", "zip_plus4"),
    "password": ("new_password", "confirm_password"),
}


@dataclass
class AccountUpdateInput:
    email: str = ""
    phone: str = ""
    carrier: str = ""
    address: str = ""
    zip_code: str = ""
    zip_plus4: str = ""
    password: str = field(default="", repr=False)
    new_password: str = field(default="", repr=False)
    confirm_password: str = field(default="", repr=False)


@dataclass
class AccountUpdateView:
    session_token: str
    section: str = ""
    account: AccountUpdateInput | None = None
    errors: dict[str, str] = field(default_factory=dict)

    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        actor = get_session(self.session_token)
        if actor is None:
            return message_response("Sign in to continue.", HTTPStatus.UNAUTHORIZED)
        include_address = self.section in ("", "address")
        account = Account.get_by_id(actor["user_id"], include_address=include_address)
        if account is None or account.user is None:
            return message_response("Account not found.", HTTPStatus.NOT_FOUND)
        address = account.address if include_address else None
        current_address = {
            "address": (address.street or "") if address else "",
            "zip_code": (address.zip_code or "") if address else "",
            "zip_plus4": (address.zip_plus4 or "") if address else "",
        }
        current_account = {
            name: str(getattr(account.user, name) or "")
            for name in ("name", "email", "phone", "carrier", "dob")
        }
        if self.account is None:
            values = current_account
        else:
            values = {
                key: value
                for key, value in asdict(self.account).items()
                if key not in {"password", "new_password", "confirm_password"}
            }
        if not self.section:
            return page_response(
                "AccountProfileView",
                {"role": actor["role_name"], "account": {**values, **current_address}},
                status=status,
            )
        return page_response(
            "AccountUpdateView",
            {
                "role": actor["role_name"],
                "section": self.section,
                "account": {
                    key: values.get(key, "")
                    for key in PROFILE_EDIT_FIELDS[self.section]
                    if self.section != "password"
                },
                **(
                    {"current_address": current_address}
                    if self.section == "address"
                    else {}
                ),
                **(
                    {"current_account": current_account}
                    if self.section == "account"
                    else {}
                ),
                "errors": self.errors,
                "carriers": sorted(Carrier.__members__),
                "csrf_token": generate_csrf_token(
                    self.session_token, "/account_settings"
                ),
            },
            status=status,
        )
