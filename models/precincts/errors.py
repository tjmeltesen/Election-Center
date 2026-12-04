"""Field-level errors raised by precinct management (UC01)."""

from http import HTTPStatus


class PrecinctError(ValueError):
    """Safe field messages for a rejected precinct operation; nothing is saved."""

    def __init__(
        self, errors: dict[str, str], status: HTTPStatus = HTTPStatus.BAD_REQUEST
    ) -> None:
        super().__init__("; ".join(errors.values()))
        self.errors = errors
        self.status = status
