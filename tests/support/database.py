"""Isolated MySQL schema lifecycle and SQLModel test-data cleanup."""

from pathlib import Path
import os
import re
import uuid

from sqlalchemy import create_engine
from sqlmodel import SQLModel, delete

from db.sql import read_sql_file
from models import schema
from models.dbservice import DBService

TEST_SCHEMA = f"soft_fund_test_{os.getpid()}_{uuid.uuid4().hex[:8]}"
SCHEMA_FILE = Path(__file__).resolve().parents[2] / "db" / "schema.sql"


def prepare_test_schema() -> None:
    """Rebuild only the dedicated test schema from repository SQL."""
    server = create_engine(
        DBService.engine().url.set(database="mysql"), hide_parameters=True
    )
    try:
        with server.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as connection:
            connection.exec_driver_sql(f"DROP DATABASE IF EXISTS `{TEST_SCHEMA}`")
            connection.exec_driver_sql(
                f"CREATE DATABASE `{TEST_SCHEMA}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
    finally:
        server.dispose()
    os.environ["DB_SCHEMA"] = TEST_SCHEMA
    DBService.reset_engine()
    with DBService.transaction() as session:
        for statement in read_sql_file(SCHEMA_FILE):
            session.connection().exec_driver_sql(statement)


def drop_test_schema() -> None:
    """Drop only this process's generated schema after its fixtures finish."""
    if re.fullmatch(r"soft_fund_test_[0-9]+_[0-9a-f]{8}", TEST_SCHEMA) is None:
        raise RuntimeError("Test cleanup requires a generated test schema")
    engine = DBService.engine()
    if engine.url.database != TEST_SCHEMA:
        raise RuntimeError("Test cleanup requires this run's database connection")
    url = engine.url
    DBService.reset_engine()
    server = create_engine(url.set(database="mysql"), hide_parameters=True)
    try:
        with server.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as connection:
            connection.exec_driver_sql(f"DROP DATABASE IF EXISTS `{TEST_SCHEMA}`")
    finally:
        server.dispose()


def reset_test_data() -> None:
    """Delete mapped rows in dependency order, preserving seeded roles."""
    if os.environ.get("DB_SCHEMA") != TEST_SCHEMA:
        raise RuntimeError("Test cleanup requires the dedicated test schema")
    with DBService.transaction() as session:
        for table in reversed(SQLModel.metadata.sorted_tables):
            if table.name != "role":
                session.exec(delete(table))
