"""Dataclass for the Users Table

    Some sample uses:

    user = UserData.get_user("username") -> a UserData, or None
    if user and user.password_matches(typed_password):
        ...

    new_hash = UserData.hash_for_storage("new password")
    UserData.create("username", new_hash, "address", "email", "319-319-3193")
"""

import re
from dataclasses import dataclass
from datetime import datetime

import mysql.connector

from models.dbservice import DBService
from services.security import hashing

# Every query selects these columns so a row from the database becomes a UserData with UserData(**row).
_COLUMNS = """
    username,
    password_hash,
    address,
    email,
    phone,
    phone_carrier,
    failed_attempts, 
    locked_until
"""


def normalize_email(email: str) -> str:
    return email.strip().lower()


def normalize_phone(phone: str | None) -> str | None:
    if phone is None:
        return None
    digits = re.sub(r"\D", "", phone)
    return digits or None


@dataclass
class UserData:
    username: str
    password_hash: str
    address: str | None #i forget which of these are required and i'm too lazy to check the questions
    email: str
    phone: str | None
    phone_carrier: str | None = None
    failed_attempts: int = 0 #set these two automatically so the 5 arg form is still valid
    locked_until: datetime | None = None

    def validate(self) -> bool:
        return len(self.username) > 0 and self.password_hash.startswith("scrypt$")

    @staticmethod
    def _from_row(row: dict | None) -> "UserData | None":
        if row is None:
            return None
        return UserData(**row)

    @staticmethod
    def hash_for_storage(password: str) -> str:
        return hashing.hash_password(password)

    def password_matches(self, password: str) -> bool:
        return hashing.verify_password(password, self.password_hash)
    
    @staticmethod
    def create(
        username: str, password_hash: str, address: str, email: str, phone: str | None = None,
        phone_carrier: str | None = None) -> "UserData | None":
        user = UserData( #returns none if email or phone are already taken
            username=username,
            password_hash=password_hash, #please use hash_for_storage
            address=address, 
            email=normalize_email(email),
            phone=normalize_phone(phone),
            phone_carrier=phone_carrier,
        )
        if not user.validate():
            return None

        try:
            DBService.execute(
                "INSERT INTO users (username, password_hash, address, email, phone, phone_carrier) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (user.username, user.password_hash, user.address, user.email, user.phone, user.phone_carrier),
            )
        except mysql.connector.IntegrityError:
            return None
        return user
    

    @staticmethod
    def get_user(username: str) -> "UserData | None":
        row = DBService.get_row(
            f"SELECT {_COLUMNS} FROM users WHERE username = %s", (username,)
        )
        return UserData._from_row(row)

    @staticmethod
    def get_by_email(email: str) -> "UserData | None":
        row = DBService.get_row(
            f"SELECT {_COLUMNS} FROM users WHERE email = %s", (normalize_email(email),)
        )
        return UserData._from_row(row)

    @staticmethod
    def get_by_phone(phone: str) -> "UserData | None":
        digits = normalize_phone(phone)
        if digits is None:
            return None
        row = DBService.get_row(
            f"SELECT {_COLUMNS} FROM users WHERE phone = %s", (digits,)
        )
        return UserData._from_row(row)


    def update(self) -> None:
        self.email = normalize_email(self.email)
        self.phone = normalize_phone(self.phone)
        DBService.execute(
            """
            UPDATE users
            SET password_hash = %s, address = %s, email = %s, phone = %s,
                phone_carrier = %s, failed_attempts = %s, locked_until = %s
            WHERE username = %s
            """,
            (
                self.password_hash, self.address, self.email, self.phone, self.phone_carrier,
                self.failed_attempts, self.locked_until, self.username,
            ),
        )

    def remove(self) -> None:
        DBService.execute("DELETE FROM users WHERE username = %s", (self.username,))

        
    def record_failed_login(self, max_attempts: int, lockout_minutes: int) -> datetime | None:
        """Count one failed login, and lock the account once it reaches max_attempts.

        Done in a single UPDATE so two wrong guesses at the same moment are both
        counted. Returns locked_until afterwards (None if the account isn't locked).
        """
        with DBService.transaction() as cursor:
            # MySQL applies SET assignments left to right, so locked_until is
            # computed from the count *before* it's incremented on the next line.
            cursor.execute(
                """
                UPDATE users
                SET locked_until = IF(failed_attempts + 1 >= %s,
                                        UTC_TIMESTAMP() + INTERVAL %s MINUTE,
                                        locked_until),
                    failed_attempts = failed_attempts + 1
                WHERE username = %s
                """,
                (max_attempts, lockout_minutes, self.username),
            )
            cursor.execute(
                "SELECT failed_attempts, locked_until FROM users WHERE username = %s",
                (self.username,),
            )
            row = cursor.fetchone()

        if row is not None:
            self.failed_attempts = row["failed_attempts"]
            self.locked_until = row["locked_until"]
        return self.locked_until

    def clear_failed_logins(self) -> None:
        """Reset the failed-attempt count and remove any lock."""
        DBService.execute(
            "UPDATE users SET failed_attempts = 0, locked_until = NULL WHERE username = %s",
            (self.username,),
        )
        self.failed_attempts = 0
        self.locked_until = None

    def set_password(self, new_password: str) -> None:
        """Hash and save a new password, changing only that column."""
        self.password_hash = UserData.hash_for_storage(new_password)
        DBService.execute(
            "UPDATE users SET password_hash = %s WHERE username = %s",
            (self.password_hash, self.username),
        )