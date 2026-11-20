"""Pytest fixtures shared by the test suite."""

import os
from collections.abc import Iterator

import pytest

from support.mysql_server import prepare_test_schema, reset_test_data


@pytest.fixture(scope="session")
def test_schema() -> Iterator[None]:
    """Load the test schema once for tests that request it."""
    saved = os.environ.get("DB_SCHEMA")
    try:
        prepare_test_schema()
        yield
    finally:
        if saved is None:
            os.environ.pop("DB_SCHEMA", None)
        else:
            os.environ["DB_SCHEMA"] = saved


@pytest.fixture(scope="module")
def shared_test_schema(test_schema: None) -> Iterator[None]:
    """Share the loaded schema for one test file, then wipe it."""
    yield
    reset_test_data()
