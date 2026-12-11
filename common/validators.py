"""Shared input normalization and validation helpers."""

import re
from datetime import UTC, date, datetime

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_10_RE = re.compile(r"^\d{10}$")
ZIP_RE = re.compile(r"^\d{5}$")
ZIP_PLUS4_RE = re.compile(r"^\d{4}$")
CODE_6_RE = re.compile(r"^\d{6}$")
CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
MULTILINE_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
POSITIVE_INT_MAX = 2_147_483_647

CARRIER_DOMAINS: dict[str, str] = {
    "AT_T": "@txt.att.net",
    "VERIZON": "@vtext.com",
    "T_MOBILE": "@tmomail.net",
    "SPRINT": "@messaging.sprintpcs.com",
    "US_CELLULAR": "@email.uscc.net",
    "BOOST_MOBILE": "@sms.myboostmobile.com",
    "CRICKET": "@sms.cricketwireless.net",
    "METRO_PCS": "@mymetropcs.com",
    "XFINITY_MOBILE": "@vtext.com",
    "REPUBLIC_WIRELESS": "@text.republicwireless.com",
    "GOOGLE_FI": "@msg.fi.google.com",
    "Other": "",
}
CARRIER_CHOICES: list[str] = [k for k in CARRIER_DOMAINS if k != "Other"]


def normalize_whitespace(value: str | None) -> str:
    return " ".join((value or "").split())


def has_control_chars(value: str, *, allow_multiline: bool = False) -> bool:
    pattern = MULTILINE_CONTROL_RE if allow_multiline else CONTROL_CHAR_RE
    return bool(pattern.search(value))


def normalize_email(value: str | None) -> str:
    return (value or "").strip().lower()


def normalize_phone(value: str | None) -> str | None:
    digits = re.sub(r"\D", "", value or "")
    if not digits:
        return None
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


def valid_password(password: str | None) -> bool:
    return bool(password and len(password) >= 7)


def parse_positive_int(value: str | int | None) -> int | None:
    if value is None or value == "":
        return None
    try:
        num = int(value)
    except (TypeError, ValueError):
        return None
    return num if 1 <= num <= POSITIVE_INT_MAX else None


def parse_dob(value: str | None) -> date | None:
    if not value:
        return None
    try:
        parsed = date.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed > datetime.now(UTC).date():
        return None
    return parsed
