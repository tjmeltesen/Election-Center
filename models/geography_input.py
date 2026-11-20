from dataclasses import dataclass
from http import HTTPStatus


# what the form sends for one geographic unit, all text until it's checked
# name = the unit's name
# code = the two-letter code, only states use it
# parent_id = the id of the unit it lives under, blank for states
# constituency_id = only precincts use it, the constituency they're mapped to
# blank means not mapped, None means the form didn't send it so leave it alone
@dataclass
class GeographyInput:
    name: str = ""
    code: str = ""
    parent_id: str = ""
    constituency_id: str | None = None


# raised when the input can't be saved
# errors = field name -> message to show next to that field
# status = the http code to answer with, 400 unless told otherwise
class GeographyValidationError(ValueError):
    def __init__(
        self, errors: dict[str, str], status: HTTPStatus = HTTPStatus.BAD_REQUEST
    ) -> None:
        super().__init__("Geography information is invalid")
        self.errors = errors
        self.status = status
