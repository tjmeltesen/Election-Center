"""Explicit public JSON projections; never serialize ORM internals."""

from dataclasses import fields, is_dataclass
from datetime import UTC, date, datetime
from enum import Enum
from http import HTTPStatus
from typing import Any

from controllers.base.rendering import page_response
from controllers.base.response import Response

MODEL_FIELDS = {
    "BallotSnapshot": "election_id precinct_id election_name precinct_name races",
    "BallotRace": "race_id name display_order candidates",
    "BallotCandidate": "candidate_id name display_order",
    "Election": "election_id name start_date end_date election_status",
    "Race": "race_id election_id name office_name constituency_id term_length_years unopposed",
    "Candidate": (
        "candidate_id race_id name party_affiliation biography "
        "platform_summary display_order"
    ),
    "State": "state_id state_code state_name",
    "County": "county_id state_id county_name",
    "City": "city_id county_id city_name",
    "Precinct": "precinct_id city_id constituency_id precinct_name",
    "Constituency": "constituency_id city_id constituency_name",
    "PrecinctProfile": (
        "polling_location office_name office_phone office_email office_mailing_address"
    ),
    "PrecinctConstituency": "elected_body constituency_id",
}
PRIVATE_FIELDS = {
    "password",
    "new_password",
    "confirmed_password",
    "confirm_password",
    "password_hash",
    "temporary_password",
    "session_token",
    "security_answer",
}


def public_data(value: Any) -> Any:
    """Project known display state, refusing arbitrary objects and secret fields."""
    if isinstance(value, Enum):
        return value.value
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, datetime):
        utc_value = value if value.tzinfo else value.replace(tzinfo=UTC)
        return utc_value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {
            str(k): public_data(v) for k, v in value.items() if k not in PRIVATE_FIELDS
        }
    if isinstance(value, (list, tuple, set)):
        return [public_data(item) for item in value]
    name = type(value).__name__
    if name == "Account":
        user, role = value.user, value.role
        return {
            "user_id": value.user_id,
            "name": user.name if user else "",
            "email": user.email if user else "",
            "role_name": role.role_name if role else "",
            "account_status": value.account_status,
            "precinct_id": value.precinct_id,
        }
    if name in MODEL_FIELDS:
        return {
            key: public_data(getattr(value, key, None))
            for key in MODEL_FIELDS[name].split()
        }
    if is_dataclass(value):
        result = {
            f.name: public_data(getattr(value, f.name))
            for f in fields(value)
            if f.name not in PRIVATE_FIELDS
        }
        for key in ("pages", "first", "last", "complete"):
            if hasattr(type(value), key):
                result[key] = public_data(getattr(value, key))
        return result
    raise TypeError(f"No public projection for {name}")


def view_response(view: Any, status: HTTPStatus | None = HTTPStatus.OK) -> Response:
    data = public_data(view)
    name = type(view).__name__
    if name in {
        "AccountListView",
        "AccountDetailView",
        "AccountCreationView",
        "AccountCreationResultView",
    }:
        data["role"] = getattr(view, "viewer_role", "") or "Administrator"
    if name == "AccountCreationView":
        display_fields = {
            "name",
            "email",
            "phone",
            "carrier",
            "dob",
            "address",
            "zip_code",
            "zip_plus4",
            "role_name",
        }
        data["account"] = {
            key: value
            for key, value in data["account"].items()
            if key in display_fields
        }
    if name in {"ElectionResultView", "GeographyResultView"}:
        status = status or (
            HTTPStatus.CREATED if view.outcome == "added" else HTTPStatus.OK
        )
    if name in {"AccountCreationView", "AccountUpdateView"}:
        from services.external.messaging.components.base import Carrier

        data["carriers"] = sorted(Carrier.__members__)
    return page_response(name, data, status=status or HTTPStatus.OK)
