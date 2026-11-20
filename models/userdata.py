"""User records and personal details, independent of account permissions."""

from dataclasses import dataclass, field

from models.dbservice import DBService
from services.security import hashing
from services.security.submissionValidation import (
    normalize_email,
    normalize_name,
    normalize_phone,
)

_SELECT_QUERY = (
    "SELECT ur.record_id, ur.user_id, ur.email, ur.phone, ur.carrier, ur.password_hash, ur.name, ur.dob "
    "FROM user_record AS ur"
)


@dataclass
class UserData:
    email: str
    password_hash: str = field(repr=False)
    name: str = ""
    phone: str | None = None
    carrier: str | None = None
    dob: str | None = None
    user_id: int | None = None
    record_id: int | None = None

    def __post_init__(self) -> None:
        self.email = normalize_email(self.email)
        self.name = normalize_name(self.name)
        self.phone = normalize_phone(self.phone)
        self.carrier = self.carrier or "Other"
        self.dob = str(self.dob) if self.dob else None

    @staticmethod
    def hash_for_storage(password: str) -> str:
        return hashing.hash_password(password)

    def password_matches(self, password: str) -> bool:
        return hashing.verify_password(password, self.password_hash)

    @staticmethod
    def get_by_email(email: str) -> "UserData | None":
        row = DBService.get_row(
            f"{_SELECT_QUERY} WHERE ur.email = %s",
            (normalize_email(email),),
        )
        return UserData(**row) if row is not None else None

    @staticmethod
    def get_by_phone(phone: str) -> "UserData | None":
        digits = normalize_phone(phone)
        if not digits:
            return None
        row = DBService.get_row(
            f"{_SELECT_QUERY} WHERE ur.phone = %s",
            (digits,),
        )
        return UserData(**row) if row is not None else None

    @staticmethod
    def get_by_id(user_id: int) -> "UserData | None":
        row = DBService.get_row(
            f"{_SELECT_QUERY} WHERE ur.user_id = %s",
            (user_id,),
        )
        return UserData(**row) if row is not None else None

    @staticmethod
    def create(
        user_id: int,
        email: str,
        password_hash: str,
        name: str = "",
        phone: str | None = None,
        carrier: str | None = None,
        dob: str | None = None,
    ) -> "UserData":
        """Insert personal details for an existing account."""
        if user_id <= 0:
            raise ValueError("An existing account is required")
        record = UserData(email, password_hash, name, phone, carrier, dob, user_id)
        DBService.execute(
            "INSERT INTO user_record (user_id, email, phone, carrier, password_hash, name, dob) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                user_id,
                record.email,
                record.phone,
                record.carrier,
                record.password_hash,
                record.name,
                record.dob,
            ),
        )
        saved = DBService.get_row(
            "SELECT record_id FROM user_record WHERE user_id = %s", (user_id,)
        )
        if saved is None:
            raise RuntimeError("User record creation returned no record")
        record.record_id = saved["record_id"]
        return record

    def update(self) -> None:
        """Update personal details without changing account state."""
        if self.user_id is None or self.user_id <= 0:
            raise ValueError("An existing account is required")
        if UserData.get_by_id(self.user_id) is None:
            raise ValueError("User record does not exist")
        DBService.execute(
            "UPDATE user_record SET password_hash = %s, email = %s, phone = %s, carrier = %s, "
            "name = %s, dob = %s WHERE user_id = %s",
            (
                self.password_hash,
                self.email,
                self.phone,
                self.carrier,
                self.name,
                self.dob,
                self.user_id,
            ),
        )

    def set_password(self, new_password: str) -> None:
        self.password_hash = self.hash_for_storage(new_password)
        DBService.execute(
            "UPDATE user_record SET password_hash = %s WHERE email = %s",
            (self.password_hash, self.email),
        )

    @staticmethod
    def save_password_hash(user_id: int, password_hash: str) -> None:
        """Save only the password hash for an account."""
        DBService.execute(
            "UPDATE user_record SET password_hash = %s WHERE user_id = %s",
            (password_hash, user_id),
        )
