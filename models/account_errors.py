"""Safe account-creation errors derived from database constraint identities."""

import re
from typing import Literal

from mysql.connector import IntegrityError

_DUPLICATE_KEY = re.compile(r"\bfor key ['`\"]([^'`\"]+)['`\"]", re.IGNORECASE)


class DuplicateAccountField(ValueError):
    """An authoritative unique constraint rejected a normalized account field."""

    def __init__(self, field: Literal["email", "phone"]) -> None:
        self.field = field
        super().__init__(f"An account already uses this {field}")


def duplicate_account_field(error: IntegrityError) -> DuplicateAccountField | None:
    """Inspect only a known constraint name, never the submitted duplicate value."""
    if error.errno != 1062:
        return None
    match = _DUPLICATE_KEY.search(error.msg or "")
    if match is None:
        return None
    constraint = match.group(1).rsplit(".", 1)[-1]
    if constraint == "email":
        return DuplicateAccountField("email")
    if constraint == "phone":
        return DuplicateAccountField("phone")
    return None
