"""Tests for the DB connection context manager (project-hub#169)."""
import sqlite3

import pytest
from tools.db import db_connection


def test_lock_inside_with_body_propagates_operationalerror():
    """A lock raised inside the with-body must reach the caller unchanged.

    The retry must only wrap connection setup; retrying the body is impossible
    from a context manager (it may already have written). Before the fix the
    retry loop wrapped the yield, so the OperationalError thrown into the
    generator was caught and the generator yielded again, making
    @contextmanager raise "generator didn't stop after throw()".
    """
    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        with db_connection():
            raise sqlite3.OperationalError("database is locked")


def test_non_lock_operationalerror_from_body_propagates():
    """A non-lock OperationalError from the body also propagates unchanged."""
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        with db_connection():
            raise sqlite3.OperationalError("no such table: bogus")


def test_body_executes_normally():
    """The happy path still yields a usable connection."""
    with db_connection() as conn:
        row = conn.execute("SELECT 1 AS value").fetchone()
    assert row["value"] == 1
