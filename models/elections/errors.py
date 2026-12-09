"""Election form inputs and the errors the election pages show."""

from dataclasses import dataclass, field
from http import HTTPStatus

from sqlalchemy.exc import IntegrityError


@dataclass
class ElectionInput:
    """Raw election form text, precinct_ids is the multi-pick."""

    title: str = ""
    polling_date: str = ""
    start_time: str = ""
    end_time: str = ""
    precinct_ids: tuple[str, ...] = ()
    end_date: str = ""
    time_zone: str = "UTC"


@dataclass
class RaceInput:
    """Raw race form text, term_length is still text."""

    election_id: str = ""
    constituency_id: str = ""
    office_name: str = ""
    race_title: str = ""
    term_length: str = ""
    precinct_ids: tuple[str, ...] = ()


@dataclass
class CandidateInput:
    """Raw candidate form text, party/bio/platform can be blank."""

    race_id: str = ""
    full_name: str = ""
    party_affiliation: str = ""
    biography: str = ""
    platform_summary: str = ""


@dataclass
class CandidateSetupInput(CandidateInput):
    existing_candidate_id: str = ""


@dataclass
class RaceSetupInput:
    race: RaceInput | None = None
    candidates: list[CandidateSetupInput] = field(default_factory=list)
    existing_race_id: str = ""


class ElectionValidationError(ValueError):
    """Bad input; errors is field -> message, status is 400/404/409."""

    def __init__(
        self, errors: dict[str, str], status: HTTPStatus = HTTPStatus.BAD_REQUEST
    ) -> None:
        super().__init__("Election information is invalid")
        self.errors = errors
        self.status = status


def election_error(
    error: IntegrityError, duplicate: dict[str, str], missing: dict[str, str]
) -> None:
    """Turn a duplicate (1062) or missing parent (1452) into a field error, re-raise the rest."""
    code = getattr(error.orig, "args", (None,))[0]
    if code == 1062:
        raise ElectionValidationError(duplicate, HTTPStatus.CONFLICT) from None
    if code == 1452:
        raise ElectionValidationError(missing) from None
    raise error


def validation_error(error: ValueError) -> ElectionValidationError:
    """Model ValueError -> form error; plain messages show up on the save action as a 409."""
    if isinstance(error, ElectionValidationError):
        return error
    detail = error.args[0] if error.args else ""
    if isinstance(detail, dict):
        return ElectionValidationError({str(k): str(v) for k, v in detail.items()})
    return ElectionValidationError({"save": str(detail)}, HTTPStatus.CONFLICT)
