"""Tests for the DB connection context manager (project-hub#169)."""
import sqlite3

import pytest
import tools.db as db_module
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


def test_connection_is_closed_when_the_body_raises():
    with pytest.raises(sqlite3.OperationalError):
        with db_connection() as conn:
            raise sqlite3.OperationalError("database is locked")

    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


@pytest.fixture()
def no_sleep(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(db_module.time, "sleep", sleeps.append)
    return sleeps


def test_lock_during_setup_is_retried(monkeypatch, no_sleep):
    real_get_connection = db_module.get_connection
    calls = {"n": 0}

    def flaky_get_connection():
        calls["n"] += 1
        if calls["n"] < 3:
            raise sqlite3.OperationalError("database is locked")
        return real_get_connection()

    monkeypatch.setattr(db_module, "get_connection", flaky_get_connection)

    with db_connection() as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1

    assert calls["n"] == 3
    assert len(no_sleep) == 2


def test_lock_during_setup_raises_after_the_last_attempt(monkeypatch, no_sleep):
    calls = {"n": 0}

    def locked_get_connection():
        calls["n"] += 1
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db_module, "get_connection", locked_get_connection)

    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        with db_connection():
            pass

    assert calls["n"] == db_module._BUSY_RETRY_COUNT


def test_other_setup_errors_are_not_retried(monkeypatch, no_sleep):
    calls = {"n": 0}

    def broken_get_connection():
        calls["n"] += 1
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(db_module, "get_connection", broken_get_connection)

    with pytest.raises(sqlite3.OperationalError, match="unable to open database file"):
        with db_connection():
            pass

    assert calls["n"] == 1
    assert no_sleep == []


def test_get_connection_closes_the_connection_when_a_pragma_fails(monkeypatch):
    opened: list = []
    real_connect = sqlite3.connect

    class FailingPragmaConnection:
        def __init__(self, real):
            self._real = real
            self.closed = False
            self.row_factory = None

        def execute(self, sql, *args):
            if sql.startswith("PRAGMA journal_mode"):
                raise sqlite3.OperationalError("database is locked")
            return self._real.execute(sql, *args)

        def close(self):
            self.closed = True
            self._real.close()

    def connect(*args, **kwargs):
        conn = FailingPragmaConnection(real_connect(*args, **kwargs))
        opened.append(conn)
        return conn

    monkeypatch.setattr(db_module.sqlite3, "connect", connect)

    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        db_module.get_connection()

    assert len(opened) == 1
    assert opened[0].closed
