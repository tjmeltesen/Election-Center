"""Regression tests for MySQL schema initialization."""

from sqlalchemy import create_engine, inspect

from db.initdb import create_database
from models.dbservice import DBService
from support.database import TEST_SCHEMA


def test_create_database_from_connection_without_default_schema(test_schema):
    server = create_engine(
        DBService.engine().url.set(database=""), hide_parameters=True
    )
    try:
        with server.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as connection:
            assert inspect(connection).default_schema_name is None
            create_database(connection, TEST_SCHEMA)
            assert inspect(connection).has_table("election_eligibility", TEST_SCHEMA)
    finally:
        server.dispose()
