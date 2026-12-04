"""Pytest fixtures shared by the test suite."""

from collections.abc import Iterator
import os

import pytest

from support.database import drop_test_schema, prepare_test_schema, TEST_SCHEMA


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Classify tests by the database fixtures in their dependency closure."""
    for item in items:
        database = {"test_schema", "isolated_database"}.intersection(item.fixturenames)
        item.add_marker(pytest.mark.integration if database else pytest.mark.unit)


@pytest.fixture(scope="session")
def test_schema() -> Iterator[None]:
    """Load the test schema once for tests that request it."""
    saved = os.environ.get("DB_SCHEMA")
    try:
        prepare_test_schema()
        yield
    finally:
        try:
            if os.environ.get("DB_SCHEMA") == TEST_SCHEMA:
                drop_test_schema()
        finally:
            if saved is None:
                os.environ.pop("DB_SCHEMA", None)
            else:
                os.environ["DB_SCHEMA"] = saved
