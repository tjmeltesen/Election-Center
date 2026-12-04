"""Geography validation exceptions and MySQL constraint-error translation."""

from http import HTTPStatus

from sqlalchemy.exc import IntegrityError

from models.geographic.dependencies import GEOGRAPHY_PARENTS
from services.security.submissionValidation import field_errors


class GeographyValidationError(ValueError):
    """Raised when geographic input fails validation or constraints."""

    def __init__(
        self, errors: dict[str, str], status: HTTPStatus = HTTPStatus.BAD_REQUEST
    ) -> None:
        super().__init__("Geography information is invalid")
        self.errors = errors
        self.status = status


def geography_error(
    error: IntegrityError, level: str, *, updating: bool = False, deleting: bool = False
) -> None:
    code = getattr(error.orig, "args", (None,))[0]
    if code == 1062:
        parent = GEOGRAPHY_PARENTS.get(level)
        message = (
            "A state with this code or name already exists"
            if level == "state"
            else f"A {level} with this name already exists in this {parent}"
        )
        raise GeographyValidationError(
            {"save" if level == "state" else "name": message}, HTTPStatus.CONFLICT
        ) from None
    if code == 1452:
        if updating and level == "precinct":
            raise GeographyValidationError(
                {
                    "constituency_id": (
                        "That constituency can't be used for this precinct, it was "
                        "removed or is in a different city. Reload the form and try again."
                    )
                }
            ) from None
        parent = GEOGRAPHY_PARENTS.get(level, "city")
        raise GeographyValidationError(
            {"parent_id": f"Select an existing {parent}"}
        ) from None
    if deleting and code == 1451:
        noun = "electoral constituency" if level == "constituency" else level
        raise GeographyValidationError(
            {"save": f"This {noun} is still in use and can't be deleted"},
            HTTPStatus.CONFLICT,
        ) from None
    raise error
