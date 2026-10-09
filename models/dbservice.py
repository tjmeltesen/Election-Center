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
"""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import mysql.connector
from dotenv import load_dotenv

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"

Params = tuple | list


class DBService:
    @staticmethod
    def _connect():
        load_dotenv(ENV_FILE)

        missing = [key for key in ("DB_USER", "DB_SCHEMA") if not os.getenv(key)]
        if missing:
            raise RuntimeError(
                f"Missing {', '.join(missing)}. Check .env or ask for an example if need be."
            )
        
        return mysql.connector.connect(
            host=os.getenv("DB_HOST", "localhost"),
            port=int(os.getenv("DB_PORT", "3306")),
            user=os.environ["DB_USER"],
            password=os.getenv("DB_PASSWORD", ""),
            database=os.environ["DB_SCHEMA"],
        )
    
    @staticmethod
    @contextmanager
    def transaction() -> Iterator[Any]:
        conn = DBService._connect()
        try:
            cursor = conn.cursor(dictionary=True, buffered=True)
            yield cursor
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    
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
    