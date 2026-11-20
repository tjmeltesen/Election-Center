"""Nonsecret input, result and validation state for Administrator provisioning."""

from dataclasses import dataclass
from http import HTTPStatus
from typing import Literal

NotificationStatus = Literal["sent", "failed", "superseded"]


@dataclass
class AccountCreationInput:
    name: str = ""
    email: str = ""
    phone: str = ""
    carrier: str = ""
    dob: str = ""
    address: str = ""
    zip_code: str = ""
    role_name: str = ""


@dataclass
class AccountCreationResult:
    user_id: int
    notification_status: NotificationStatus


class AccountCreationValidationError(ValueError):
    def __init__(
        self, errors: dict[str, str], status: HTTPStatus = HTTPStatus.BAD_REQUEST
    ) -> None:
        super().__init__("Account information is invalid")
        self.errors = errors
        self.status = status
