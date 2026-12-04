"""Voter search operations (UC04) exposed to request handlers.

Read-only by design: nothing here writes voter data (UC04-FR11). The only
write is the append-only search audit record (UC04-NFR05).
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime

from models.auditing.search_audit import (
    criteria_summary,
    last_search_summary,
    record_search,
)
from models.voter_search import (
    GeographyOptions,
    VoterPage,
    VoterProfile,
    VoterSearchCriteria,
    age_on,
    geography_options,
    get_voter_profile,
    search_voters,
)

__all__ = [
    "GeographyOptions",
    "ProfileField",
    "VoterPage",
    "VoterSearchCriteria",
    "format_profile_address",
    "format_profile_phone",
    "options",
    "profile_for_role",
    "search",
]

NOT_PROVIDED = "Not provided"

# Which profile fields each role may see (UC04-FR09), in display order.
# Allow-lists: a field not named here is never shown to that role.
# Identification documents are not available to any role from search.
PROFILE_FIELDS: dict[str, tuple[str, ...]] = {
    "Administrator": (
        "voter_id",
        "name",
        "dob",
        "age",
        "address",
        "county",
        "precinct",
        "status",
        "email",
        "phone",
        "carrier",
    ),
    "Poll Manager": (
        "voter_id",
        "name",
        "age",
        "address",
        "county",
        "precinct",
        "status",
    ),
}

_LABELS = {
    "voter_id": "Voter ID",
    "name": "Name",
    "dob": "Date of birth",
    "age": "Age",
    "address": "Primary residential address",
    "county": "County",
    "precinct": "Precinct",
    "status": "Registration status",
    "email": "Email address",
    "phone": "Phone number",
    "carrier": "Phone carrier",
}


@dataclass
class ProfileField:
    label: str
    value: str


def search(
    criteria: VoterSearchCriteria,
    *,
    actor_user_id: int,
    page: int = 1,
    sort: str = "name",
    direction: str = "asc",
) -> VoterPage:
    result = search_voters(criteria, page=page, sort=sort, direction=direction)
    summary = criteria_summary(criteria.as_params())
    if last_search_summary(actor_user_id) != summary:
        record_search(actor_user_id, summary, result.total)
    return result


def options() -> GeographyOptions:
    return geography_options()


def format_profile_address(profile: VoterProfile) -> str:
    """Format the address fields for display."""
    zip_code = profile.zip or ""
    if zip_code and profile.zip_plus4:
        zip_code = f"{zip_code}-{profile.zip_plus4}"
    place = ", ".join(part for part in (profile.city, profile.state) if part)
    last_line = " ".join(part for part in (place, zip_code) if part)
    return "\n".join(part for part in (profile.street, last_line) if part)


def format_profile_phone(phone: str | None) -> str:
    """Format a stored ten-digit phone number for display."""
    if phone and len(phone) == 10 and phone.isdigit():
        return f"({phone[:3]}) {phone[3:6]}-{phone[6:]}"
    return phone or ""


def profile_for_role(
    voter_id: int, role: str, *, today: date | None = None
) -> list[ProfileField] | None:
    allowed = PROFILE_FIELDS.get(role)
    if allowed is None:
        raise PermissionError(f"Role may not view voter profiles: {role!r}")
    profile = get_voter_profile(voter_id)
    if profile is None:
        return None
    today = today or datetime.now(UTC).date()

    def format_field(profile: VoterProfile, key: str, today: date) -> str:
        match key:
            case "voter_id":
                return str(profile.voter_id)
            case "dob":
                return profile.dob.isoformat() if profile.dob else ""
            case "age":
                return str(age_on(profile.dob, today)) if profile.dob else ""
            case "address":
                return format_profile_address(profile)
            case "phone":
                return format_profile_phone(profile.phone)
            case _:
                return str(getattr(profile, key) or "")

    return [
        ProfileField(_LABELS[key], format_field(profile, key, today) or NOT_PROVIDED)
        for key in allowed
    ]
