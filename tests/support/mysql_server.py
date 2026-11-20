"""Point DBService at an empty test schema built from db/schema.sql."""

import os
import re

from db.init_db import SCHEMA_FILE, split_statements
from models.dbservice import DBService

TEST_SCHEMA = "test"
_SERVER_SCHEMA = "mysql"
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_]+$")


def prepare_test_schema() -> None:
    """Replace the test schema with the repository schema and use it."""
    _check_identifier(TEST_SCHEMA)
    os.environ["DB_SCHEMA"] = _SERVER_SCHEMA
    DBService.execute(f"DROP DATABASE IF EXISTS `{TEST_SCHEMA}`")
    DBService.execute(
        f"CREATE DATABASE `{TEST_SCHEMA}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
    )
    os.environ["DB_SCHEMA"] = TEST_SCHEMA
    _apply_schema()


def _check_identifier(name: str) -> None:
    if _IDENTIFIER.fullmatch(name) is None:
        raise ValueError(f"Invalid schema name: {name}")


def _apply_schema() -> None:
    """Create the repository tables inside the selected test schema."""
    with DBService.transaction() as cursor:
        for statement in split_statements(SCHEMA_FILE.read_text(encoding="utf-8-sig")):
            cursor.execute(statement)


def reset_test_data() -> None:
    """Remove rows from the test schema while keeping the seeded roles."""
    os.environ["DB_SCHEMA"] = TEST_SCHEMA
    with DBService.transaction() as cursor:
        cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
        cursor.execute("SHOW FULL TABLES WHERE Table_type = 'BASE TABLE'")
        column = f"Tables_in_{TEST_SCHEMA}"
        for row in cursor.fetchall():
            name = str(row[column])
            if name == "role":
                continue
            _check_identifier(name)
            cursor.execute(f"TRUNCATE TABLE `{name}`")
        cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
