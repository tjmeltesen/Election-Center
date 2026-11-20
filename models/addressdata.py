"""Address records linked to accounts by user_id."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from models.dbservice import DBService

_SELECT_QUERY = (
    "SELECT address_id, user_id, street, city_id, zip AS zip_code, zip_plus4, verified "
    "FROM address"
)
_ADDRESS_COLUMNS = {
    "street": "street",
    "zip_code": "zip",
    "city_id": "city_id",
    "zip_plus4": "zip_plus4",
}


@dataclass
class AddressData:
    """One account's address, read and saved through DBService."""

    user_id: int
    street: str
    address_id: int | None = None
    city_id: int | None = None
    zip_code: str | None = None
    zip_plus4: str | None = None
    verified: bool = False

    def __post_init__(self) -> None:
        self.verified = bool(self.verified)

    @staticmethod
    def get_by_user_id(user_id: int) -> AddressData | None:
        """Read the unique address saved for an account."""
        row = DBService.get_row(f"{_SELECT_QUERY} WHERE user_id = %s", (user_id,))
        return AddressData(**row) if row is not None else None

    @staticmethod
    def create(
        user_id: int,
        street: str,
        zip_code: str | None = None,
        *,
        city_id: int | None = None,
        zip_plus4: str | None = None,
    ) -> AddressData:
        """Insert an address; an existing address is a conflict."""
        address_data = AddressData(
            user_id=user_id,
            street=street,
            city_id=city_id,
            zip_code=zip_code,
            zip_plus4=zip_plus4,
        )
        address_data._require_valid_address()
        DBService.execute(
            "INSERT INTO address (user_id, street, zip, city_id, zip_plus4) "
            "VALUES (%s, %s, %s, %s, %s)",
            (user_id, street, zip_code, city_id, zip_plus4),
        )
        saved = DBService.get_row(
            "SELECT address_id FROM address WHERE user_id = %s", (user_id,)
        )
        if saved is None:
            raise RuntimeError("Address creation returned no address")
        address_data.address_id = saved["address_id"]
        return address_data

    def _require_valid_address(self) -> None:
        if self.user_id <= 0:
            raise ValueError("An existing account is required")
        if not self.street:
            raise ValueError("A street address is required")

    def update(self) -> None:
        """Save all location fields on an existing address and mark it verified."""
        self._require_valid_address()
        self._update()

    def update_street(self, street: str) -> None:
        """Save only the street, preserving other database fields."""
        if not street:
            raise ValueError("A street address is required")
        self._update_field("street", street)

    def update_city_id(self, city_id: int | None) -> None:
        """Save or clear only the city link."""
        self._update_field("city_id", city_id)

    def update_zip_code(self, zip_code: str | None) -> None:
        """Save or clear only the ZIP, retaining leading zeroes."""
        self._update_field("zip_code", zip_code)

    def update_zip_plus4(self, zip_plus4: str | None) -> None:
        """Save or clear only the ZIP+4 extension."""
        self._update_field("zip_plus4", zip_plus4)

    def _update_field(
        self,
        field_name: Literal["street", "city_id", "zip_code", "zip_plus4"],
        value: str | int | None,
    ) -> None:
        if self.user_id <= 0:
            raise ValueError("An existing account is required")
        self._update({field_name: value})

    def _update(
        self,
        changes: dict[str, str | int | None] | None = None,
    ) -> None:
        previous = AddressData.get_by_user_id(self.user_id)
        if previous is None:
            raise ValueError("Address does not exist")
        if changes is None:
            changes = {
                "street": self.street,
                "zip_code": self.zip_code,
                "city_id": self.city_id,
                "zip_plus4": self.zip_plus4,
            }
        assignments = ", ".join(
            f"{_ADDRESS_COLUMNS[field_name]} = %s" for field_name in changes
        )
        query = f"UPDATE address SET {assignments}, verified = %s WHERE user_id = %s"
        parameters = (*changes.values(), True, self.user_id)
        DBService.execute(query, parameters)
        for field_name, value in changes.items():
            setattr(self, field_name, value)
        self.address_id = previous.address_id
        self.verified = True
