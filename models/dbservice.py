"""Every request to MySQL should go through here.

Please call these methods instead of creating cursors yourself.

    row = DBService.get_row("SELECT ... WHERE username = %s", (username,)) -> returns the first row of the query
    rows = DBService.get_rows("SELECT ... FROM users") -> returns all the rows returned by the query
    changed = DBService.execute("UPDATE users SET ... WHERE username = %s", (..., username)) -> returns only the count of modified rows

    with DBService.transaction() as cursor:    #if you would like to use this syntax this is fine. DBService will still clean everything up for you.
        cursor.execute("UPDATE ...", (...))
        cursor.execute("INSERT ...", (...))

Always pass values as %s parameters. Never put them into the SQL string yourself.
Thread safe.


DBSERVICE UTILITY
- get_row(sql: str, params: Params = ()) -> dict[str, Any] | None:
    Returns the first row of the query.
- get_rows(sql: str, params: Params = ()) -> list[dict[str, Any]]:
    Returns all the rows returned by the query.
- execute(sql: str, params: Params = ()) -> int:
    Executes the SQL and returns the count of modified rows.
- transaction() -> Iterator[DictionaryCursor]:
    Returns a context manager that yields a cursor for the transaction.
- credential_lock(user_id: int) -> Iterator[None]:
    Returns a context manager that yields a lock for the credential updates and sending.
"""

import os
import threading

_CREDENTIAL_LOCK = threading.Lock()
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, TypeVar, cast

import mysql.connector
from mysql.connector.abstracts import MySQLConnectionAbstract
from dotenv import load_dotenv
from services.logger import get_logger

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
logger = get_logger(__name__)

Params = tuple[Any, ...] | list[Any]
Row = TypeVar("Row")


class Cursor(Protocol[Row]):
    """The cursor operations used here, with the selected result-row shape."""

    @property
    def rowcount(self) -> int: ...

    @property
    def lastrowid(self) -> int | None: ...

    def execute(self, operation: str, params: Params = ()) -> None: ...

    def fetchone(self) -> Row | None: ...

    def fetchall(self) -> list[Row]: ...

    def close(self) -> None: ...

    def __enter__(self) -> "Cursor[Row]": ...

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...


DictionaryCursor = Cursor[dict[str, Any]]
TupleCursor = Cursor[tuple[Any, ...]]


class DBService:
    @staticmethod
    def _connect() -> MySQLConnectionAbstract:
        load_dotenv(ENV_FILE)

        missing = [key for key in ("DB_USER", "DB_SCHEMA") if not os.getenv(key)]
        if missing:
            raise RuntimeError(
                f"Missing {', '.join(missing)}. Check .env or ask for an example if need be."
            )

        return cast(
            MySQLConnectionAbstract,
            mysql.connector.connect(
                host=os.getenv("DB_HOST", "localhost"),
                port=int(os.getenv("DB_PORT", "3306")),
                user=os.environ["DB_USER"],
                password=os.getenv("DB_PASSWORD", ""),
                database=os.environ["DB_SCHEMA"],
                autocommit=False,
                time_zone="+00:00",
            ),
        )

    @staticmethod
    @contextmanager
    def transaction() -> Iterator[DictionaryCursor]:
        try:
            conn = DBService._connect()
        except Exception:
            logger.exception("Database connection failed before transaction started")
            raise
        try:
            cursor = cast(DictionaryCursor, conn.cursor(dictionary=True, buffered=True))
            yield cursor
            conn.commit()
        except Exception:
            logger.exception("Database transaction failed: rolling back")
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    @contextmanager
    def credential_lock(user_id: int) -> Iterator[None]:
        """Serialize credential updates and sending without extending transactions."""
        if user_id <= 0:
            raise ValueError("An existing account is required")
        with _CREDENTIAL_LOCK:
            yield

    @staticmethod
    def get_row(sql: str, params: Params = ()) -> dict[str, Any] | None:
        with DBService.transaction() as cursor:
            cursor.execute(sql, params)
            return cursor.fetchone()

    @staticmethod
    def get_rows(sql: str, params: Params = ()) -> list[dict[str, Any]]:
        with DBService.transaction() as cursor:
            cursor.execute(sql, params)
            return cursor.fetchall()

    @staticmethod
    def execute(sql: str, params: Params = ()) -> int:
        with DBService.transaction() as cursor:
            cursor.execute(sql, params)
            return cursor.rowcount
