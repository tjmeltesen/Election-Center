"""SQLModel sessions shared implicitly by one atomic model workflow."""

import os
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from sqlalchemy import Engine, URL
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import MultipleResultsFound, NoResultFound
from sqlmodel import SQLModel, Session, create_engine

from services.logger import get_logger

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(ENV_FILE)

logger = get_logger(__name__)
_SESSION: ContextVar[Session | None] = ContextVar("database_session", default=None)
# ponytail: process-wide lock; per-account locks if credential throughput matters
_CREDENTIAL_LOCK = threading.RLock()
_ENGINE: Engine | None = None


class _Rows:
    """Buffered, detached rows with the ScalarResult accessors callers use."""

    __slots__ = ("_rows",)

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return list(self._rows)

    def first(self) -> Any | None:
        return self._rows[0] if self._rows else None

    def one(self) -> Any:
        if len(self._rows) == 1:
            return self._rows[0]
        if not self._rows:
            raise NoResultFound("No row was found when one was required")
        raise MultipleResultsFound("Multiple rows were found when one was required")

    def one_or_none(self) -> Any | None:
        if len(self._rows) > 1:
            raise MultipleResultsFound("Multiple rows were found when one was required")
        return self._rows[0] if self._rows else None


class DBService:
    @classmethod
    def engine(cls) -> Engine:
        global _ENGINE
        from models import schema  # register table mappings

        if _ENGINE is not None:
            return _ENGINE
        if not os.getenv("DB_USER") or not os.getenv("DB_SCHEMA"):
            raise RuntimeError("Set DB_USER and DB_SCHEMA in .env")
        _ENGINE = create_engine(
            URL.create(
                "mysql+pymysql",
                username=os.environ["DB_USER"],
                password=os.getenv("DB_PASSWORD", ""),
                host=os.getenv("DB_HOST", "localhost"),
                port=int(os.getenv("DB_PORT", "3306")),
                database=os.environ["DB_SCHEMA"],
                query={"charset": "utf8mb4"},
            ),
            pool_pre_ping=True,
            hide_parameters=True,
            connect_args={"init_command": "SET time_zone = '+00:00'"},
        )
        return _ENGINE

    @classmethod
    def reset_engine(cls) -> None:
        """Drop the cached engine after tests change DB_SCHEMA."""
        global _ENGINE
        if _ENGINE is not None:
            _ENGINE.dispose()
            _ENGINE = None

    @classmethod
    @contextmanager
    def transaction(cls) -> Iterator[Session]:
        current = _SESSION.get()
        if current is not None:
            try:
                yield current
            except Exception:
                current.info["rollback_only"] = True
                raise
            return
        callbacks: list[Callable[[], None]] = []
        with Session(cls.engine(), expire_on_commit=False, autoflush=False) as session:
            token = _SESSION.set(session)
            session.info["after_commit"] = callbacks
            try:
                yield session
                if session.info.get("rollback_only"):
                    raise RuntimeError("A nested database operation failed")
                session.commit()
            except Exception:
                session.rollback()
                logger.error(
                    "Database operation failed; transaction rolled back", private=True
                )
                raise
            finally:
                _SESSION.reset(token)
        for callback in callbacks:
            callback()

    @staticmethod
    def in_transaction() -> bool:
        return _SESSION.get() is not None

    @staticmethod
    def after_commit(callback: Callable[[], None]) -> None:
        current = _SESSION.get()
        if current is None:
            callback()
        else:
            current.info["after_commit"].append(callback)

    @staticmethod
    @contextmanager
    def credential_lock(user_id: int) -> Iterator[None]:
        if user_id <= 0:
            raise ValueError("An existing account is required")
        with _CREDENTIAL_LOCK:
            yield

    @staticmethod
    def execute(query: Any) -> Any:
        """Run a statement or persist a row; returned records are detached."""
        with DBService.transaction() as session:
            if isinstance(query, SQLModel):
                session.add(query)
                session.flush()
                session.expunge_all()
                return query
            result = session.exec(query)
            if isinstance(result, CursorResult):
                return result
            rows = result.all()
            session.expunge_all()
            return _Rows(rows)
