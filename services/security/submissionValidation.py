"""Field rules for submitted information. Check them at entry, then store the result."""

from collections.abc import Mapping
from datetime import UTC, date, datetime
import re
from typing import Annotated, Any

from pydantic import BeforeValidator, ValidationError

from services.external.messaging.components.base import Carrier

ALLOWED_ROLES = {"Administrator", "Poll Manager", "Voter"}
ALLOWED_STATUSES = {"Approved", "Pending", "Denied", "Suspended"}

IDENTIFIER_PATTERN = re.compile(
    r"^(?:[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|[0-9]{10})$"
)
CODE_PATTERN = re.compile(r"^[0-9]{6}$")
_ZIP_PATTERN = re.compile(r"[0-9]{5}")
_TOKEN_HASH_PATTERN = re.compile(r"[0-9a-fA-F]{64}")
_PHONE_TEXT = re.compile(r"[0-9()+.\s-]+")
_FIELD_LIMITS = {"name": 255, "email": 255, "address": 255, "carrier": 100}
_CREATION_FIELDS = (
    "name",
    "email",
    "phone",
    "carrier",
    "dob",
    "address",
    "zip_code",
    "zip_plus4",
    "role_name",
)


def normalize_email(email: str | None) -> str:
    """Normalize an email address: strip whitespace and lowercase."""
    return email.strip().lower() if email else ""


def normalize_phone(phone: str | None) -> str | None:
    """Remove formatting; None means absent, empty digits remain invalid."""
    if not phone:
        return None
    return re.sub(r"[^0-9]", "", str(phone))


def normalize_role(role_val: Any) -> str | None:
    """Accept exactly one supported role; never choose among multiple values."""
    if isinstance(role_val, str):
        candidates = role_val.split(",")
    elif isinstance(role_val, (list, tuple)):
        candidates = list(role_val)
    else:
        return None
    if len(candidates) != 1 or not isinstance(candidates[0], str):
        return None
    normalized = candidates[0].strip()
    return normalized if normalized in ALLOWED_ROLES else None


def normalize_account_status(status_val: str | None) -> str | None:
    """Normalize account status value; returns None if not allowed."""
    if not status_val:
        return None
    normalized = status_val.strip().title()
    return normalized if normalized in ALLOWED_STATUSES else None


def valid_password(password: str, confirm_password: str | None = None) -> bool:
    """Validate password length (>= 7 chars) and matching confirmation if provided."""
    if not password or len(password) < 7:
        return False
    if confirm_password is not None and password != confirm_password:
        return False
    return True


def valid_email(email: str) -> bool:
    return "@" in email and valid_identifier(email)


def valid_identifier(identifier: str) -> bool:
    """Validate that identifier is either a valid email address or a 10-digit phone number."""
    identifier = identifier.strip() if identifier else ""
    return bool(IDENTIFIER_PATTERN.fullmatch(identifier))


def valid_code(code: str) -> bool:
    """Validate that code is a 6-digit one-time code."""
    code = code.strip() if code else ""
    return bool(CODE_PATTERN.fullmatch(code))


def normalize_name(name: str | None) -> str:
    return " ".join((name or "").split())


def normalize_street(address: str | None) -> str | None:
    address = (address or "").strip()
    return address or None


def normalize_zip(zip_code: str | None) -> str | None:
    zip_code = (zip_code or "").strip()
    return zip_code or None


def valid_zip(zip_code: str) -> bool:
    return bool(_ZIP_PATTERN.fullmatch(zip_code))


def valid_address(address: str | None, zip_code: str | None) -> bool:
    """A ZIP requires a street and five digits. An absent ZIP needs no street."""
    if zip_code is None:
        return True
    return bool(address) and valid_zip(zip_code)


def valid_name(name: str) -> bool:
    return bool(name)


def valid_phone(phone: str | None) -> bool:
    return phone is None or (len(phone) == 10 and phone.isdigit())


def valid_phone_text(value: str) -> bool:
    """Accept a phone only when its visible text yields exactly ten digits."""
    return bool(_PHONE_TEXT.fullmatch(value)) and valid_phone(normalize_phone(value))


def parsed_date(value: str) -> date | None:
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def valid_dob(dob: str | None) -> bool:
    return not dob or parsed_date(dob) is not None


def valid_role(role_name: str) -> bool:
    return role_name in ALLOWED_ROLES


def valid_account_status(status: str) -> bool:
    return status in ALLOWED_STATUSES


def valid_token_hash(token_hash: str) -> bool:
    """Accept exactly 64 ASCII hexadecimal characters without trimming."""
    return bool(_TOKEN_HASH_PATTERN.fullmatch(token_hash))


def normalize_submission(form: dict[str, Any]) -> dict[str, Any]:
    """Trim form fields except passwords, and normalize recovery identifiers."""
    cleaned: dict[str, Any] = {}
    for field_name, field_value in form.items():
        if isinstance(field_value, str) and field_name not in {
            "password",
            "confirm_password",
            "new_password",
            "confirmed_password",
        }:
            field_value = field_value.strip()

        if field_name == "identifier" and isinstance(field_value, str):
            cleaned[field_name] = (
                normalize_email(field_value)
                if "@" in field_value
                else (normalize_phone(field_value) or field_value)
            )
        else:
            cleaned[field_name] = field_value

    return cleaned


def validate_creation(data: Mapping[str, object]) -> dict[str, str]:
    """Validate provisioning form fields without importing persistence models.

    Accepts the string fields in _CREATION_FIELDS and returns normalized values.
    ZIP+4 is optional. Missing required, invalid, and unexpected fields raise
    ValueError with field messages that do not expose submitted values.

    The provisioning workflow resolves role_name to a role ID, generates hashes,
    and divides these values among Account, User, and Address create calls. This
    function validates form data only; it does not authenticate or write rows.
    """
    values: dict[str, str] = {}
    errors = {name: "Unexpected field" for name in data if name not in _CREATION_FIELDS}
    for field_name in _CREATION_FIELDS:
        value = data.get(field_name, "")
        if not isinstance(value, str):
            errors[field_name] = "Enter a text value"
            continue
        value = value.strip()
        if field_name == "name":
            value = normalize_name(value)
        elif field_name == "email":
            value = normalize_email(value)
        try:
            values[field_name] = _validate_provision_field(field_name, value)
        except ValueError as error:
            errors[field_name] = str(error)
    if errors:
        raise ValueError(errors)
    return values


def _validate_provision_field(field_name: str, value: str) -> str:
    """Validate and normalize one account provisioning field."""
    if field_name == "zip_plus4":
        if value and not re.fullmatch(r"[0-9]{4}", value):
            raise ValueError("ZIP+4 extension must contain four digits")
        return value
    if not value:
        label = field_name.replace("_", " ").capitalize()
        raise ValueError(f"{label} is required")
    limit = _FIELD_LIMITS.get(field_name)
    if limit is not None and len(value) > limit:
        raise ValueError(
            f"{field_name.capitalize()} must be at most {limit} characters"
        )

    if field_name == "email":
        if not valid_email(value):
            raise ValueError("Enter a valid email address")
    elif field_name == "phone":
        if not valid_phone_text(value):
            raise ValueError("Enter a 10-digit phone number")
        return normalize_phone(value) or ""
    elif field_name == "carrier":
        if value not in Carrier.__members__:
            raise ValueError("Select a supported carrier")
    elif field_name == "dob":
        birthday = parsed_date(value)
        if birthday is None:
            raise ValueError("Enter a valid date of birth")
        if birthday > datetime.now(UTC).date():
            raise ValueError("Date of birth cannot be in the future")
        return birthday.isoformat()
    elif field_name == "zip_code":
        if not valid_zip(value):
            raise ValueError("ZIP must contain five digits")
    elif field_name == "role_name":
        if not valid_role(value):
            raise ValueError("Select exactly one supported role")
    return value


def field_errors(error: ValidationError) -> dict[str, str]:
    """Return field messages without submitted values or validator contexts."""
    return {
        (str(detail["loc"][0]) if detail["loc"] else "__root__"): detail[
            "msg"
        ].removeprefix("Value error, ")
        for detail in error.errors(include_input=False, include_context=False)
    }


def normalize_geography_name(value: object) -> object:
    """Normalize a geographic name before checking the column length."""
    if not isinstance(value, str):
        return value
    name = normalize_name(value)
    if not valid_name(name):
        raise ValueError("Name is required")
    if re.search(r"[\x00-\x1f\x7f]", name):
        raise ValueError("Name contains characters that are not allowed")
    return name


GeographyName = Annotated[str, BeforeValidator(normalize_geography_name)]
