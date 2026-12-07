"""Tests for the SQLite FTS5 full-text index (project-hub#150)."""
from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

import pytest
from tools import search_index as idx_module
from tools.attachments import attach_file, remove_attachment
from tools.db import init_db
from tools.notes import add_note, delete_note, update_note
from tools.projects import create_project
from tools.search import search_notes
from tools.search_index import index_available, search_index_rows

# See test_attachments.py: sources must live under the resolved OS temp root so the
# path-traversal guard in attach_file() accepts them on both POSIX and Windows.
_HOME = Path(tempfile.gettempdir()).resolve()


def _trigram_supported() -> bool:
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE VIRTUAL TABLE t USING fts5(x, tokenize='trigram')")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()


# The real-index tests need a SQLite with FTS5 + trigram (>= 3.34). Where that is missing
# the plugin falls back to LIKE (its own test below), so skip rather than fail spuriously.
requires_fts = pytest.mark.skipif(
    not _trigram_supported(), reason="SQLite build lacks FTS5/trigram (< 3.34)"
)


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr("tools.projects.get_docs_root", lambda: tmp_path)
    return create_project("Index Project")


def _attach_markdown(note_id: int, tmp_path: Path, name: str, text: str) -> None:
    """Attach a .md file — its own text becomes the extracted attachment text."""
    src = tmp_path / name
    src.write_text(text, encoding="utf-8")
    attach_file(note_id, str(src), home_override=_HOME)


def _note_ids(rows: list[dict]) -> set[int]:
    return {r["note_id"] for r in rows}


# ---------------------------------------------------------------------------
# Availability
# ---------------------------------------------------------------------------

@requires_fts
def test_index_available_after_init(project):
    # conftest ran init_db(); the local SQLite supports FTS5/trigram.
    assert index_available() is True


# ---------------------------------------------------------------------------
# Acceptance #1: substring query finds a compound word in note and attachment
# ---------------------------------------------------------------------------

@requires_fts
def test_substring_matches_compound_word_in_note(project):
    note = add_note(project["id"], "Kuendigung", "Die Kuendigungsfrist betraegt drei Monate.")

    rows = search_index_rows("Kuendigungsfrist")

    assert note["id"] in _note_ids(rows)
    assert any(r["source_type"] == "note" for r in rows)


@requires_fts
def test_substring_matches_text_inside_attachment(project, tmp_path):
    note = add_note(project["id"], "Mail", "siehe Anhang")
    _attach_markdown(
        note["id"], tmp_path, "decision.md",
        "Entscheidung: wir nehmen Angebot B fuer das Teilzahlungsmodell.",
    )

    rows = search_index_rows("Teilzahlungsmodell")

    assert note["id"] in _note_ids(rows)
    attachment_hits = [r for r in rows if r["source_type"] == "attachment"]
    assert len(attachment_hits) == 1
    assert attachment_hits[0]["source_ref"] == "decision.md"


@requires_fts
def test_note_content_not_in_attachment_rows(project):
    note = add_note(project["id"], "Topic", "unique-note-token-xyz")

    rows = search_index_rows("unique-note-token-xyz")

    assert _note_ids(rows) == {note["id"]}
    assert all(r["source_type"] == "note" for r in rows)


# ---------------------------------------------------------------------------
# Acceptance #2: update / delete note and attachment removal are reflected
# ---------------------------------------------------------------------------

@requires_fts
def test_update_note_reflected_in_index(project):
    note = add_note(project["id"], "Draft", "old-marker-term")

    update_note(note["id"], content="new-marker-term")

    assert _note_ids(search_index_rows("old-marker-term")) == set()
    assert note["id"] in _note_ids(search_index_rows("new-marker-term"))


@requires_fts
def test_delete_note_removes_from_index(project):
    note = add_note(project["id"], "Doomed", "soon-to-be-deleted-term")
    assert note["id"] in _note_ids(search_index_rows("soon-to-be-deleted-term"))

    delete_note(note["id"])

    assert search_index_rows("soon-to-be-deleted-term") == []


@requires_fts
def test_remove_attachment_removes_its_row_only(project, tmp_path):
    note = add_note(project["id"], "Has Attachment", "note-body-term")
    _attach_markdown(note["id"], tmp_path, "att.md", "attachment-only-term here")
    assert _note_ids(search_index_rows("attachment-only-term")) == {note["id"]}

    remove_attachment(note["id"], "att.md")

    # Attachment text gone from the index...
    assert search_index_rows("attachment-only-term") == []
    # ...but the note itself is still indexed.
    assert note["id"] in _note_ids(search_index_rows("note-body-term"))


@requires_fts
def test_attach_file_adds_attachment_row(project, tmp_path):
    note = add_note(project["id"], "Note", "body")
    assert search_index_rows("late-attachment-term") == []

    _attach_markdown(note["id"], tmp_path, "late.md", "late-attachment-term inside")

    rows = search_index_rows("late-attachment-term")
    assert any(r["source_type"] == "attachment" and r["source_ref"] == "late.md" for r in rows)


# ---------------------------------------------------------------------------
# Acceptance: project scope
# ---------------------------------------------------------------------------

@requires_fts
def test_search_index_rows_scoped_to_project(tmp_path, monkeypatch):
    monkeypatch.setattr("tools.projects.get_docs_root", lambda: tmp_path)
    p1 = create_project("Scope One")
    p2 = create_project("Scope Two")
    n1 = add_note(p1["id"], "A", "shared-scope-term")
    n2 = add_note(p2["id"], "B", "shared-scope-term")

    assert _note_ids(search_index_rows("shared-scope-term")) == {n1["id"], n2["id"]}
    assert _note_ids(search_index_rows("shared-scope-term", project_id=p1["id"])) == {n1["id"]}


@requires_fts
def test_blank_query_returns_empty(project):
    add_note(project["id"], "Note", "content")
    assert search_index_rows("") == []
    assert search_index_rows("   ") == []


# ---------------------------------------------------------------------------
# Acceptance #3: build on first start, idempotent on second
# ---------------------------------------------------------------------------

@requires_fts
def test_second_init_is_idempotent(project):
    add_note(project["id"], "Keep", "idempotent-marker-term")
    before = sorted(tuple(sorted(r.items())) for r in search_index_rows("idempotent-marker-term"))

    init_db()  # a second startup

    after = sorted(tuple(sorted(r.items())) for r in search_index_rows("idempotent-marker-term"))
    assert after == before  # no duplicate rows, nothing dropped


@requires_fts
def test_backfill_indexes_preexisting_notes(tmp_path, monkeypatch):
    # Simulate an existing database that predates the index: drop the FTS table,
    # add data through the (now no-op) sync hooks, then rebuild at startup.
    monkeypatch.setattr("tools.projects.get_docs_root", lambda: tmp_path)
    project = create_project("Legacy")

    from tools.db import db_connection
    with db_connection() as conn:
        with conn:
            conn.execute(f"DROP TABLE {idx_module.FTS_TABLE}")
    assert index_available() is False

    note = add_note(project["id"], "Old Note", "legacy-backfill-term")
    _attach_markdown(note["id"], tmp_path, "legacy.md", "legacy-attachment-term")
    # Index absent, so nothing is searchable yet.
    assert search_index_rows("legacy-backfill-term") == []

    init_db()  # rebuild + backfill

    assert index_available() is True
    assert note["id"] in _note_ids(search_index_rows("legacy-backfill-term"))
    assert note["id"] in _note_ids(search_index_rows("legacy-attachment-term"))


# ---------------------------------------------------------------------------
# Acceptance #4: fail-closed to LIKE when FTS5/trigram is unavailable
# ---------------------------------------------------------------------------

def test_missing_fts5_falls_back_without_error(tmp_path, monkeypatch):
    monkeypatch.setattr(idx_module, "fts5_trigram_available", lambda conn: False)

    # Fresh database initialised while FTS5 is "unavailable".
    db_file = tmp_path / "nofts.db"
    import tools.db as db_module
    monkeypatch.setattr(db_module, "get_db_path", lambda: db_file)
    monkeypatch.setattr("tools.projects.get_docs_root", lambda: tmp_path)
    init_db()

    # Flag reports the fallback; no index table exists.
    assert index_available() is False

    project = create_project("No FTS")
    add_note(project["id"], "Note", "fallback-term here")

    # Sync hooks are no-ops (they did not raise above), and LIKE search still works.
    assert search_index_rows("fallback-term") == []
    assert len(search_notes("fallback-term")) == 1
