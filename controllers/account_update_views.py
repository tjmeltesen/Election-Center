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
        actor = get_session(self.session_token)
        if actor is None:
            return message_response("Sign in to continue.", HTTPStatus.UNAUTHORIZED)
        account = Account.get_by_id(
            actor["user_id"], include_address=self.account is None
        )
        if account is None or account.user is None:
            return message_response("Account not found.", HTTPStatus.NOT_FOUND)
        if self.account is None:
            user, address = account.user, account.address
            values = {
                name: str(getattr(user, name) or "")
                for name in ("name", "email", "phone", "carrier", "dob")
            }
            values.update(
                address=(address.street or "") if address else "",
                zip_code=(address.zip_code or "") if address else "",
                zip_plus4=(address.zip_plus4 or "") if address else "",
            )
        else:
            values = {
                key: value
                for key, value in asdict(self.account).items()
                if key != "password"
            }
        return page_response(
            "AccountUpdateView",
            {
                "role": actor["role_name"],
                "account": values,
                "errors": self.errors,
                "carriers": sorted(Carrier.__members__),
                "csrf_token": generate_csrf_token(
                    self.session_token, "/account_settings"
                ),
            },
            status=status,
        )
