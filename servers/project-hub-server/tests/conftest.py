"""Test configuration — uses an in-memory SQLite database."""
import sqlite3

import pytest


def trigram_supported() -> bool:
    """True if this Python's SQLite build has FTS5 with the trigram tokenizer (>= 3.34)."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE VIRTUAL TABLE t USING fts5(x, tokenize='trigram')")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "fts: needs SQLite FTS5 with the trigram tokenizer; skipped where the build lacks it "
        "(test_search_index.py::test_fts_present_in_ci fails CI instead of skipping silently)",
    )


def pytest_collection_modifyitems(config, items):
    if trigram_supported():
        return
    skip = pytest.mark.skip(reason="SQLite build lacks FTS5/trigram (< 3.34)")
    for item in items:
        if "fts" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def in_memory_db(monkeypatch, tmp_path):
    """Redirect all DB operations to a temporary file-based SQLite database.

    Uses tmp_path (unique per test) so each test starts with a clean slate.
    """
    db_file = tmp_path / "test.db"

    import tools.db as db_module
    import tools.search_index as search_index_module
    monkeypatch.setattr(db_module, "get_db_path", lambda: db_file)
    # The FTS capability probe is cached per process; reset it so a test that simulates a
    # missing FTS5/trigram is not overridden by an earlier test's cached result.
    monkeypatch.setattr(search_index_module, "_capable", None)

    from tools.db import init_db
    init_db()

    yield db_file
