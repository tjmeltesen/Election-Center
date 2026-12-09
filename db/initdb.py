"""Initialize or upgrade the project schema, with an optional full reset."""

import argparse
from collections.abc import Mapping
import hashlib
import os
from pathlib import Path
import re
import sys

from dotenv import dotenv_values, load_dotenv
from pydantic import ValidationError
from sqlalchemy import Connection, create_engine, inspect
from sqlalchemy.exc import SQLAlchemyError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from db.sql import read_sql_file
from models.dbservice import DBService
from models.users.account import Account
from models.users.user import User, UserBase
from services.logger import get_logger
from services.security.submissionValidation import valid_name, valid_password

DB_DIR = Path(__file__).resolve().parent
logger = get_logger(__name__)


class ConstituencyMigrationError(ValueError):
    """Existing mappings cannot be reduced to one same-city constituency."""


def read_config(*, env_file_only: bool = False) -> dict[str, str]:
    """Load the same database settings used by the application."""
    env_file = DB_DIR.parent / ".env"
    settings: Mapping[str, str | None]
    if env_file_only:
        settings = dotenv_values(env_file)
    else:
        load_dotenv(env_file)
        settings = os.environ
    config = {
        "DB_HOST": settings.get("DB_HOST") or "localhost",
        "DB_PORT": settings.get("DB_PORT") or "3306",
        "DB_SCHEMA": settings.get("DB_SCHEMA") or "",
        "DB_USER": settings.get("DB_USER") or "",
        "DB_PASSWORD": settings.get("DB_PASSWORD") or "",
    }
    if not config["DB_USER"] or not re.fullmatch(
        r"[A-Za-z0-9_]{1,64}", config["DB_SCHEMA"]
    ):
        raise ValueError(
            "Set DB_USER and a DB_SCHEMA containing letters, digits or underscores."
        )
    if not 1 <= int(config["DB_PORT"]) <= 65535:
        raise ValueError("Invalid DB_PORT.")
    return config


def create_database(
    connection: Connection, database: str, *, reset: bool = False
) -> None:
    """Execute authoritative project SQL; MySQL DDL is not atomic."""
    if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", database):
        raise ValueError("Invalid database name.")
    statements = read_sql_file(DB_DIR / "schema.sql")
    reset_statements = read_sql_file(DB_DIR / "clear.sql") if reset else []
    connection.exec_driver_sql(
        f"CREATE DATABASE IF NOT EXISTS `{database}` "
        "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
    )
    connection.exec_driver_sql(f"USE `{database}`")
    if reset:
        try:
            for statement in reset_statements:
                connection.exec_driver_sql(statement)
        finally:
            try:
                connection.exec_driver_sql("SET FOREIGN_KEY_CHECKS = 1")
            except SQLAlchemyError:
                connection.invalidate()
                raise
    for statement in statements:
        connection.exec_driver_sql(statement)
    upgrade_schema(connection, schema=database)


def upgrade_schema(connection: Connection, *, schema: str | None = None) -> None:
    """Upgrade existing tables; stop the website before running initialization."""
    inspector = inspect(connection)
    columns = {
        column["name"]
        for column in inspector.get_columns("election_eligibility", schema=schema)
    }
    if "precinct_id" not in columns:
        connection.exec_driver_sql(
            "ALTER TABLE election_eligibility "
            "ADD COLUMN precinct_id INT NULL AFTER zip_at_start, "
            "ADD INDEX (precinct_id), "
            "ADD FOREIGN KEY (precinct_id) REFERENCES precinct(precinct_id) "
            "ON DELETE RESTRICT ON UPDATE CASCADE"
        )
    if inspector.has_table("precinct_constituency", schema=schema):
        rows = connection.exec_driver_sql(
            "SELECT links.precinct_id, p.city_id, p.constituency_id, "
            "links.constituency_id, c.city_id "
            "FROM precinct_constituency links "
            "LEFT JOIN precinct p ON p.precinct_id = links.precinct_id "
            "LEFT JOIN electoral_constituency c "
            "ON c.constituency_id = links.constituency_id"
        ).all()
        assignments: dict[int, int] = {}
        for precinct_id, city_id, current, constituency_id, constituency_city in rows:
            if (
                city_id is None
                or constituency_city != city_id
                or current not in (None, constituency_id)
                or assignments.get(precinct_id, constituency_id) != constituency_id
            ):
                raise ConstituencyMigrationError(
                    f"Precinct {precinct_id} has conflicting constituency assignments. "
                    "Choose one same-city constituency before upgrading; "
                    "the elected-body mappings have not been removed."
                )
            assignments[precinct_id] = constituency_id
        connection.exec_driver_sql(
            "UPDATE precinct p "
            "JOIN (SELECT DISTINCT precinct_id, constituency_id "
            "FROM precinct_constituency) links ON links.precinct_id = p.precinct_id "
            "SET p.constituency_id = links.constituency_id "
            "WHERE p.constituency_id IS NULL"
        )
        connection.exec_driver_sql("DROP TABLE precinct_constituency")
    ballot_columns = {
        column["name"]: column
        for column in inspector.get_columns("ballot", schema=schema)
    }
    if "snapshot" in ballot_columns and not ballot_columns["snapshot"]["nullable"]:
        # Keep historical snapshots while allowing the current snapshot-free model.
        connection.exec_driver_sql(
            "ALTER TABLE ballot MODIFY COLUMN snapshot JSON NULL"
        )


# Append-only tables: audit history and the record of who has voted (UC05).
APPEND_ONLY_TABLES = {
    "audit_event": "Audit records are append-only",
    "election_participation": "Cast votes cannot be withdrawn",
}


def create_audit_triggers(connection: Connection) -> None:
    """Prevent updates and deletions of append-only rows, keeping existing triggers."""
    existing = {
        row["TRIGGER_NAME"]
        for row in connection.exec_driver_sql(
            "SELECT TRIGGER_NAME FROM information_schema.TRIGGERS "
            "WHERE TRIGGER_SCHEMA = DATABASE()"
        ).mappings()
    }
    for table, message in APPEND_ONLY_TABLES.items():
        for operation in ("UPDATE", "DELETE"):
            name = f"{table}_no_{operation.lower()}"
            if name not in existing:
                connection.exec_driver_sql(
                    f"CREATE TRIGGER `{name}` BEFORE {operation} ON {table} "
                    "FOR EACH ROW SIGNAL SQLSTATE '45000' "
                    f"SET MESSAGE_TEXT = '{message}'"
                )


def read_bootstrap() -> tuple[str, str, str] | None:
    """Validate configuration before DDL; return email, password hash, and name."""
    email, password, name = (
        os.getenv(key, "")
        for key in (
            "BOOTSTRAP_ADMIN_EMAIL",
            "BOOTSTRAP_ADMIN_PASSWORD",
            "BOOTSTRAP_ADMIN_NAME",
        )
    )
    if not any((email, password, name)):
        return None
    if not all((email, password, name)) or not valid_password(password):
        raise ValueError(
            "Supply valid BOOTSTRAP_ADMIN_EMAIL/PASSWORD/NAME settings together."
        )
    try:
        record = UserBase.model_validate(
            dict(
                user_id=1,
                email=email,
                password_hash=User.hash_for_storage(password),
                name=name,
            )
        )
    except ValidationError:
        raise ValueError("Invalid bootstrap administrator configuration.") from None
    if not valid_name(record.name):
        raise ValueError("Invalid bootstrap administrator configuration.")
    return record.email, record.password_hash, record.name


def initialize(
    config: dict[str, str],
    bootstrap: tuple[str, str, str] | None,
    *,
    reset: bool = False,
    insert_only: bool = False,
) -> None:
    """Serialize setup through bootstrap while using normal model transactions."""
    database = config["DB_SCHEMA"]
    lock_name = (
        "soft_fund_init:" + hashlib.sha256(database.lower().encode()).hexdigest()[:48]
    )
    server = create_engine(
        DBService.engine().url.set(database=""), hide_parameters=True
    )
    try:
        with server.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as connection:
            acquired = connection.exec_driver_sql(
                "SELECT GET_LOCK(%s, %s)", (lock_name, 30)
            ).scalar_one()
            if acquired != 1:
                raise RuntimeError("Database initialization lock is unavailable.")
            try:
                if not insert_only:
                    create_database(connection, database, reset=reset)
                    create_audit_triggers(connection)
                if bootstrap is not None:
                    Account.bootstrap(*bootstrap)
            finally:
                # An invalidated connection has already lost its session and lock.
                if not connection.invalidated:
                    try:
                        connection.exec_driver_sql(
                            "SELECT RELEASE_LOCK(%s)", (lock_name,)
                        )
                    except SQLAlchemyError:
                        connection.invalidate()
                        raise
    finally:
        server.dispose()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--reset", action="store_true", help="Reset the database")
    action.add_argument(
        "--insert", action="store_true", help="Insert the bootstrap administrator"
    )
    parser.add_argument(
        "-y", "--yes", action="store_true", help="Confirm reset without prompting"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        config = read_config()
        if args.reset and not args.yes:
            answer = input(f"Delete all project data in {config['DB_SCHEMA']}? [y/n] ")
            if answer.strip().lower() != "y":
                return 0
        os.environ.update(config)
        bootstrap = read_bootstrap()
        initialize(config, bootstrap, reset=args.reset, insert_only=args.insert)
    except ConstituencyMigrationError as error:
        logger.error("Database initialization stopped: %s", error, private=True)
        return 1
    except (SQLAlchemyError, OSError, ValueError, RuntimeError):
        logger.error(
            "Database initialization failed. Check configuration and database privileges.",
            private=True,
        )
        return 1
    logger.info("Database initialization complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
