"""Typed mappings of the existing MySQL schema; no schema changes on startup."""

from typing import TYPE_CHECKING, ClassVar, Optional, Self

from pydantic import PositiveInt, TypeAdapter, ValidationError, field_validator
from sqlmodel import (
    Field,
    ForeignKeyConstraint,
    Index,
    Relationship,
    SQLModel,
    col,
    delete,
    select,
)

from models.dbservice import DBService
from services.security.submissionValidation import field_errors
from services.security import submissionValidation as validation

if TYPE_CHECKING:
    from models.geographic.city import City


class AddressBase(SQLModel):
    """Validate supplied address fields, preserving ZIP leading zeroes."""

    model_config = {
        "extra": "forbid",
        "str_strip_whitespace": True,
        "hide_input_in_errors": True,
        "revalidate_instances": "always",
    }
    street: str | None = Field(default=None, min_length=1, max_length=255)
    city_id: int | None = Field(default=None, gt=0)
    zip_code: str | None = Field(default=None, min_length=5, max_length=5)
    zip_plus4: str | None = Field(default=None, min_length=4, max_length=4)

    @field_validator("street")
    @classmethod
    def require_street(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("A street address is required")
        return value

    @field_validator("zip_code")
    @classmethod
    def check_zip_code(cls, value: str | None) -> str | None:
        if value is not None and not validation.valid_zip(value):
            raise ValueError("ZIP must contain five digits")
        return value

    @field_validator("zip_plus4")
    @classmethod
    def check_zip_plus4(cls, value: str | None) -> str | None:
        if value is not None and any(char not in "0123456789" for char in value):
            raise ValueError("ZIP extension must contain four digits")
        return value


class Address(SQLModel, table=True):
    __tablename__: ClassVar[str] = "address"
    __table_args__ = (
        Index("city_id", "city_id"),
        ForeignKeyConstraint(
            ["user_id"], ["account.user_id"], ondelete="CASCADE", onupdate="CASCADE"
        ),
        ForeignKeyConstraint(
            ["city_id"], ["city.city_id"], ondelete="RESTRICT", onupdate="CASCADE"
        ),
        Index("ix_address_zip", "zip"),
    )
    address_id: int = Field(default=None, primary_key=True)
    user_id: int = Field(nullable=False, unique=True)
    city_id: int | None = Field(default=None)
    street: str = Field(max_length=255, nullable=False)
    zip_code: str | None = Field(
        default=None, max_length=5, sa_column_kwargs={"name": "zip"}
    )
    zip_plus4: str | None = Field(default=None, max_length=4)
    verified: bool = Field(
        default=False, nullable=False, sa_column_kwargs={"server_default": "0"}
    )

    city: Optional["City"] = Relationship()

    @classmethod
    def get_by_user_id(cls, user_id: int) -> Self | None:
        """Fetch the address belonging to an account.

        Args:
            user_id: Identifier of the account that owns the address.

        Returns:
            The stored address, or None if the account has no address.
        """
        return DBService.execute(select(cls).where(col(cls.user_id) == user_id)).first()

    @classmethod
    def create(cls, *, user_id: object = None, **values: object) -> Self:
        """Validate and insert a new address through DBService's session.

        Args:
            **values: Fields accepted by AddressBase, including the owning
                user_id and required street. Optional fields are city_id,
                zip_code, and zip_plus4.

        Returns:
            The persisted address, including its generated address_id.

        Raises:
            ValueError: Submitted fields fail AddressBase validation. The
                exception contains a dictionary of field error messages.
        """
        try:
            account_id = TypeAdapter(PositiveInt).validate_python(user_id)
        except ValidationError as error:
            raise ValueError(
                {"user_id": next(iter(field_errors(error).values()))}
            ) from None
        if "street" not in values:
            raise ValueError({"street": "Field required"})
        try:
            submitted = AddressBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        address = cls(user_id=account_id, **submitted.model_dump())
        DBService.execute(address)
        return address

    def update(self, **values: object) -> None:
        """Validate and save supplied fields for this address's account.

        Omitted fields remain unchanged. Fetching and saving share a transaction;
        a nonempty update marks the stored address verified and synchronizes this
        instance after the transaction succeeds.

        Args:
            **values: Fields accepted by AddressBase: street, city_id,
                zip_code, and zip_plus4. Nullable fields can be cleared with None.

        Raises:
            ValueError: The account ID is not positive, submitted fields are
                invalid, or the account has no stored address.
        """
        if self.user_id <= 0:
            raise ValueError("An existing account is required")

        try:
            submitted = AddressBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None

        changes = submitted.model_dump(exclude_unset=True)
        if not changes:
            return

        with DBService.transaction():
            previous = type(self).get_by_user_id(self.user_id)
            if previous is None:
                raise ValueError("Address does not exist")

            previous.sqlmodel_update(changes, update={"verified": True})
            DBService.execute(previous)

        self.sqlmodel_update(
            changes,
            update={"address_id": previous.address_id, "verified": True},
        )

    @classmethod
    def save_for_account(cls, user_id: int, street: str, zip_code: str | None) -> None:
        """Create, replace, or remove an account's street and ZIP atomically.

        Locks an existing address while saving. An empty street deletes the
        address; a nonempty street creates or updates it. Changes to an existing
        street or ZIP reset its verified flag to False.

        Args:
            user_id: Positive identifier of the account that owns the address.
            street: Street address, or empty text to remove the stored address.
            zip_code: Five-digit ZIP text, or None to clear the ZIP.

        Raises:
            ValueError: The account ID is not positive or submitted address fields
                fail AddressBase validation.
        """
        if user_id <= 0:
            raise ValueError("An existing account is required")
        if street:
            submitted = AddressBase.model_validate(
                {"street": street, "zip_code": zip_code}
            )
            street, zip_code = submitted.street or "", submitted.zip_code
        with DBService.transaction():
            previous = DBService.execute(
                select(cls).where(col(cls.user_id) == user_id).with_for_update()
            ).first()
            if not street:
                if previous is not None:
                    DBService.execute(delete(cls).where(col(cls.user_id) == user_id))
            elif previous is None:
                DBService.execute(
                    cls(user_id=user_id, street=street, zip_code=zip_code)
                )
            else:
                if (previous.street, previous.zip_code) != (street, zip_code):
                    previous.verified = False
                previous.street, previous.zip_code = street, zip_code
                DBService.execute(previous)
