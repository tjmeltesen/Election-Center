"""Initialize current-schema databases; only --reset deletes existing project data."""

import argparse
import os
from pathlib import Path
import re

import mysql.connector
from dotenv import load_dotenv
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from models.accountdata import AccountData
from models.dbservice import DBService
from models.userdata import UserData
from services.logger import get_logger
from services.security.submissionValidation import (
    valid_email,
    valid_name,
    valid_password,
)

DB_DIR = Path(__file__).resolve().parent
logger = get_logger(__name__)


def read_config() -> dict[str, str]:
    """Load .env and prefer the optional maintenance database identity."""
    load_dotenv(DB_DIR.parent / ".env")
    config = {
        "DB_HOST": os.getenv("DB_HOST") or "localhost",
        "DB_PORT": os.getenv("DB_PORT") or "3306",
        "DB_SCHEMA": os.getenv("DB_SCHEMA", ""),
        "DB_USER": os.getenv("DB_USER", ""),
        "DB_PASSWORD": os.getenv("DB_PASSWORD", ""),
    }
    if not config["DB_USER"] or not re.fullmatch(r"[A-Za-z0-9_]+", config["DB_SCHEMA"]):
        raise ValueError(
            "Set DB_USER and a DB_SCHEMA containing letters, digits or underscores."
        )
    if not 1 <= int(config["DB_PORT"]) <= 65535:
        raise ValueError("Invalid DB_PORT.")
    return config


def _read_statements(name: str) -> list[str]:
    # These project scripts contain no routines or semicolons inside string values.
    sql = "\n".join(
        line
        for line in (DB_DIR / name).read_text(encoding="utf-8-sig").splitlines()
        if not line.lstrip().startswith("--")
    )
    return [statement.strip() for statement in sql.split(";") if statement.strip()]


def create_database(config: dict[str, str], *, reset: bool = False) -> None:
    """Create the database directly, then build tables through DBService."""
    database = config["DB_SCHEMA"]
    if not re.fullmatch(r"[A-Za-z0-9_]+", database):
        raise ValueError("Invalid database name.")
    # Session settings do not carry across DBService.execute connections.
    statements = (
        [sql for sql in _read_statements("clear.sql") if sql.startswith("DROP TABLE")]
        if reset
        else []
    )
    statements.extend(_read_statements("schema.sql"))
    with mysql.connector.connect(
        host=config["DB_HOST"],
        port=int(config["DB_PORT"]),
        user=config["DB_USER"],
        password=config["DB_PASSWORD"],
    ) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                f"CREATE DATABASE IF NOT EXISTS `{database}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
        connection.commit()
    for statement in statements:
        DBService.execute(statement)


def create_audit_triggers() -> None:
    """Prevent updates and deletions of audit events, preserving existing triggers."""
    existing = {
        row["TRIGGER_NAME"]
        for row in DBService.get_rows(
            "SELECT TRIGGER_NAME FROM information_schema.TRIGGERS "
            "WHERE TRIGGER_SCHEMA = DATABASE() AND EVENT_OBJECT_TABLE = 'audit_event'"
        )
    }
    for operation in ("UPDATE", "DELETE"):
        name = f"audit_event_no_{operation.lower()}"
        if name not in existing:
            DBService.execute(
                f"CREATE TRIGGER `{name}` BEFORE {operation} ON audit_event "
                "FOR EACH ROW SIGNAL SQLSTATE '45000' "
                "SET MESSAGE_TEXT = 'Audit records are append-only'"
            )


def insert_admin_bootstrap() -> None:
    """Create the initial administrator through the account and user models."""
    email, password, name = (
        os.getenv(key, "")
        for key in (
            "BOOTSTRAP_ADMIN_EMAIL",
            "BOOTSTRAP_ADMIN_PASSWORD",
            "BOOTSTRAP_ADMIN_NAME",
        )
    )
    if not any((email, password, name)):
        return
    if UserData.get_by_email(email) is not None:
        return
    if not all((email, password, name)) or not valid_password(password):
        raise ValueError(
            "Supply valid BOOTSTRAP_ADMIN_EMAIL/PASSWORD/NAME settings together."
        )
    record = UserData(email, UserData.hash_for_storage(password), name)
    if not valid_email(record.email) or not valid_name(record.name):
        raise ValueError("Invalid bootstrap administrator configuration.")
    account = AccountData(
        user_record=record,
        role_name="Administrator",
        account_status="Approved",
    )
    # Initial setup has no administrator session and intentionally creates no audit event.
    account._insert_creation_records(record, None, None)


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
        if not args.insert:
            create_database(config, reset=args.reset)
            create_audit_triggers()
        insert_admin_bootstrap()
    except (mysql.connector.Error, OSError, ValueError, RuntimeError):
        logger.error(
            "Database initialization failed. Check configuration and database privileges."
        )
        return 1
    logger.info("Database initialization complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
