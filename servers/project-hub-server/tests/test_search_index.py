"""Tests for the SQLite FTS5 full-text index (project-hub#150)."""
from __future__ import annotations

import os
import sqlite3
import tempfile
from pathlib import Path

import pytest
from tools import search_index as idx_module
from tools.attachments import attach_file, attach_files, remove_attachment
from tools.db import db_connection, init_db
from tools.notes import add_note, delete_note, update_note
from tools.projects import create_project, delete_project
from tools.search import search_notes
from tools.search_index import index_available, search_index_rows
from tools.transfer import export_project, import_project

# See test_attachments.py: sources must live under the resolved OS temp root so the
# path-traversal guard in attach_file() accepts them on both POSIX and Windows.
_HOME = Path(tempfile.gettempdir()).resolve()

# The real-index tests need a SQLite with FTS5 + trigram (>= 3.34). Where that is missing
# the plugin falls back to LIKE (its own tests below), so they are skipped there (see the
# `fts` marker in conftest.py) — except on CI, where test_fts_present_in_ci fails instead.
requires_fts = pytest.mark.fts


def trigram_supported() -> bool:
    conn = sqlite3.connect(":memory:")
    try:
        return idx_module.fts5_trigram_available(conn)
    finally:
        conn.close()


def test_fts_present_in_ci():
    """On CI the full-text tests must run, not silently skip: fail loudly if a runner's
    SQLite lacks FTS5/trigram, so the feature never loses its coverage unnoticed."""
    if os.environ.get("CI") and not trigram_supported():
        pytest.fail("CI runner's SQLite lacks FTS5/trigram: the full-text tests would all skip")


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

    remove_attachment(note["id"], "att.md", confirm=True)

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
    monkeypatch.setattr(idx_module, "_capable", None)  # drop the probe cached by conftest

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


# ---------------------------------------------------------------------------
# Review round 1 regressions
# ---------------------------------------------------------------------------

@requires_fts
def test_attach_files_batch_indexes_every_attachment(project, tmp_path):
    note = add_note(project["id"], "Batch", "body")
    a = tmp_path / "one.md"
    b = tmp_path / "two.md"
    a.write_text("batch-first-term", encoding="utf-8")
    b.write_text("batch-second-term", encoding="utf-8")

    attach_files(note["id"], [str(a), str(b)], home_override=_HOME)

    assert {r["source_ref"] for r in search_index_rows("batch-first-term")} == {"one.md"}
    assert {r["source_ref"] for r in search_index_rows("batch-second-term")} == {"two.md"}


@requires_fts
def test_non_utf8_attachment_text_is_indexed_not_raised(project, tmp_path):
    """A CP1252 .md attachment (text_path = the file itself) must neither abort the attach
    nor the index sync; its text is indexed with replacement characters."""
    note = add_note(project["id"], "Legacy encoding", "body")
    src = tmp_path / "alt.md"
    src.write_bytes("Die Kündigungsfrist beträgt drei Monate".encode("cp1252"))

    result = attach_file(note["id"], str(src), home_override=_HOME)

    assert result["text_status"] == "extracted"
    assert note["id"] in _note_ids(search_index_rows("drei Monate"))


def test_backfill_failure_leaves_no_table_and_is_retried(tmp_path, monkeypatch):
    if not trigram_supported():
        pytest.skip("needs FTS5/trigram to build the index")
    monkeypatch.setattr("tools.projects.get_docs_root", lambda: tmp_path)
    project = create_project("Retry")
    note = add_note(project["id"], "Old", "retry-backfill-term")
    with db_connection() as conn:
        with conn:
            conn.execute(f"DROP TABLE {idx_module.FTS_TABLE}")

    original_insert = idx_module._insert_note_rows

    def failing_insert(*args, **kwargs):
        raise RuntimeError("simulated failure mid-backfill")

    monkeypatch.setattr(idx_module, "_insert_note_rows", failing_insert)
    init_db()  # must not raise

    # No empty, half-built table survives that would make the next start skip the backfill.
    with db_connection() as conn:
        assert not idx_module._index_exists(conn)
    assert index_available() is False

    monkeypatch.setattr(idx_module, "_insert_note_rows", original_insert)
    init_db()  # next start retries

    assert note["id"] in _note_ids(search_index_rows("retry-backfill-term"))


def test_index_table_unusable_here_falls_back_everywhere(project, tmp_path, monkeypatch):
    """A table built elsewhere but unusable on this SQLite build: search uses LIKE and
    every write path keeps working."""
    note = add_note(project["id"], "Shared DB", "unusable-index-term")
    monkeypatch.setattr(idx_module, "_capable", False)

    assert index_available() is False
    assert len(search_notes("unusable-index-term")) == 1
    update_note(note["id"], content="still-writable-term")
    other = add_note(project["id"], "Another", "x")
    _attach_markdown(other["id"], tmp_path, "f.md", "attachment text")
    remove_attachment(other["id"], "f.md", confirm=True)
    delete_note(other["id"])
    assert len(search_notes("still-writable-term")) == 1


@requires_fts
def test_search_falls_back_to_like_when_fts_query_fails(project, monkeypatch):
    import sqlite3

    import tools.search as search_module
    add_note(project["id"], "Fallback", "query-time-fallback-term")

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("no such tokenizer: trigram")

    monkeypatch.setattr(search_module, "_search_notes_fts", broken)
    results = search_notes("query-time-fallback-term")

    assert [r["title"] for r in results] == ["Fallback"]


def test_sync_hooks_no_op_without_index(project, tmp_path):
    note = add_note(project["id"], "No index", "body")
    with db_connection() as conn:
        with conn:
            conn.execute(f"DROP TABLE {idx_module.FTS_TABLE}")

    # None of these may raise while the index is absent.
    update_note(note["id"], content="changed")
    _attach_markdown(note["id"], tmp_path, "n.md", "text")
    remove_attachment(note["id"], "n.md", confirm=True)
    delete_note(note["id"])
    assert index_available() is False


@requires_fts
def test_imported_notes_are_indexed(project, tmp_path):
    add_note(project["id"], "Exported", "imported-note-term")
    export = export_project(project["id"], str(tmp_path / "export.json"))
    delete_project(project["slug"], confirm=True)
    assert search_index_rows("imported-note-term") == []

    result = import_project(export["path"])

    assert result["imported"] is True
    assert len(search_notes("imported-note-term")) == 1
    assert len(search_index_rows("imported-note-term")) == 1


@requires_fts
def test_delete_project_removes_its_index_rows(project, tmp_path):
    note = add_note(project["id"], "Gone", "deleted-project-term")
    _attach_markdown(note["id"], tmp_path, "p.md", "deleted-project-attachment-term")

    delete_project(project["slug"], confirm=True)

    assert search_index_rows("deleted-project-term") == []
    assert search_index_rows("deleted-project-attachment-term") == []


def test_update_note_reindexes_only_for_indexed_fields(project, monkeypatch):
    import tools.notes as notes_module
    note = add_note(project["id"], "Count", "body")
    calls: list[int] = []
    monkeypatch.setattr(notes_module, "sync_note_to_index", lambda nid: calls.append(nid))

    update_note(note["id"], note_type="decision", agenda="new agenda")
    assert calls == []  # type/agenda are not indexed

    update_note(note["id"], content="new body")
    update_note(note["id"], title="new title")
    assert calls == [note["id"], note["id"]]


def test_add_note_with_source_paths_indexes_once(project, tmp_path, monkeypatch):
    import tools.attachments as attachments_module
    import tools.notes as notes_module
    calls: list[int] = []
    monkeypatch.setattr(notes_module, "sync_note_to_index", lambda nid: calls.append(nid))
    monkeypatch.setattr(attachments_module, "sync_note_to_index", lambda nid: calls.append(nid))
    src = tmp_path / "source.md"
    src.write_text("source text", encoding="utf-8")

    note = add_note(project["id"], "With source", "body", source_paths=[str(src)],
                    home_override=_HOME)
    assert calls == [note["id"]]

    calls.clear()
    plain = add_note(project["id"], "Without source", "body")
    assert calls == [plain["id"]]


# ---------------------------------------------------------------------------
# Review round 2: an index that fell behind is never served, and is rebuilt (CI-7)
# ---------------------------------------------------------------------------

@requires_fts
def test_index_left_behind_elsewhere_is_not_served_and_rebuilt(project, monkeypatch):
    """A shared database edited on a machine that cannot use the index: the index falls
    behind there, so a capable machine must not serve it until it is rebuilt at start."""
    first = add_note(project["id"], "Before", "kept-current-term")

    monkeypatch.setattr(idx_module, "_capable", False)  # the other machine
    second = add_note(project["id"], "Elsewhere", "written-elsewhere-term")

    monkeypatch.setattr(idx_module, "_capable", None)  # back on a capable machine
    assert index_available() is False  # stale: not served
    assert [r["title"] for r in search_notes("written-elsewhere-term")] == ["Elsewhere"]  # LIKE

    init_db()  # next start rebuilds

    assert index_available() is True
    assert _note_ids(search_index_rows("written-elsewhere-term")) == {second["id"]}
    assert len(search_index_rows("kept-current-term")) == 1  # rebuilt, not duplicated
    assert _note_ids(search_index_rows("kept-current-term")) == {first["id"]}


@requires_fts
def test_failed_index_write_marks_index_stale_until_rebuilt(project, monkeypatch):
    import sqlite3 as _sqlite3
    original_insert = idx_module._insert_note_rows

    def failing_insert(*args, **kwargs):
        raise _sqlite3.OperationalError("simulated index write failure")

    monkeypatch.setattr(idx_module, "_insert_note_rows", failing_insert)
    note = add_note(project["id"], "Missed", "missed-by-index-term")  # must not raise

    monkeypatch.setattr(idx_module, "_insert_note_rows", original_insert)
    assert index_available() is False
    assert [r["title"] for r in search_notes("missed-by-index-term")] == ["Missed"]  # LIKE

    init_db()

    assert index_available() is True
    assert _note_ids(search_index_rows("missed-by-index-term")) == {note["id"]}


@requires_fts
def test_init_without_stale_flag_does_not_rebuild(project, monkeypatch):
    add_note(project["id"], "Stable", "stable-term")
    calls: list[int] = []
    original_insert = idx_module._insert_note_rows

    def counting_insert(*args, **kwargs):
        calls.append(1)
        return original_insert(*args, **kwargs)

    monkeypatch.setattr(idx_module, "_insert_note_rows", counting_insert)
    init_db()

    assert calls == []  # a current index is left as it is
