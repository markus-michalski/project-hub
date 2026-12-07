"""SQLite FTS5 full-text index over notes and extracted attachment text (project-hub#150).

A single FTS5 virtual table with the ``trigram`` tokenizer indexes every note (title +
content) and every attachment whose text was successfully extracted
(``text_status == "extracted"``). Trigram lets a substring query match a compound word —
"Kuendigung" finds "Kuendigungsfrist" — which the default tokenizer cannot.

The index is kept in sync by the note/attachment write paths (see ``sync_note`` /
``remove_note``, called from notes.py and attachments.py) and built once at startup for
databases that predate it (``ensure_index``, called from ``db.init_db``).

Fail-closed: if the running SQLite lacks FTS5 or the trigram tokenizer (SQLite < 3.34),
the table is never created, :func:`index_available` returns ``False``, the sync hooks are
no-ops, and callers keep using the old ``LIKE`` search (search.py; reported to the user by
project-hub#154).

One FTS5 row per source:

======== =========== ========== ============= =============== =====================
project  note_id      source_type source_ref    title           text
======== =========== ========== ============= =============== =====================
note     owning note 'note'      ''            note title      note content
attach.  owning note 'attachment' attachment    attachment      extracted text
                                  file name      file name
======== =========== ========== ============= =============== =====================

``project_id``/``note_id``/``source_type``/``source_ref`` are ``UNINDEXED`` (stored and
filterable, but not tokenised), so only ``title`` and ``text`` are searchable.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .db import db_connection

FTS_TABLE = "search_index"

_CREATE_SQL = f"""
    CREATE VIRTUAL TABLE {FTS_TABLE} USING fts5(
        project_id  UNINDEXED,
        note_id     UNINDEXED,
        source_type UNINDEXED,
        source_ref  UNINDEXED,
        title,
        text,
        tokenize = 'trigram'
    )
"""

_INSERT_SQL = (
    f"INSERT INTO {FTS_TABLE} (project_id, note_id, source_type, source_ref, title, text)"
    f" VALUES (?, ?, ?, ?, ?, ?)"
)


def fts5_trigram_available(conn: sqlite3.Connection) -> bool:
    """True if this SQLite build can create an FTS5 table with the trigram tokenizer.

    Probes with a throwaway ``temp`` table so nothing is left behind. FTS5 landed the
    trigram tokenizer in SQLite 3.34; older builds (or a build without the FTS5 module)
    make this return ``False`` and the plugin falls back to ``LIKE`` search.
    """
    try:
        conn.execute("CREATE VIRTUAL TABLE temp.__fts_probe USING fts5(x, tokenize='trigram')")
    except sqlite3.OperationalError:
        return False
    conn.execute("DROP TABLE temp.__fts_probe")
    return True


def _index_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (FTS_TABLE,)
    ).fetchone()
    return row is not None


def ensure_index(conn: sqlite3.Connection) -> bool:
    """Create the FTS index and backfill it from existing notes, once. Idempotent.

    Called from :func:`db.init_db` with the connection it already holds. Returns ``True``
    when the index is present afterwards (just built or already there), ``False`` when
    FTS5/trigram is unavailable and the plugin must fall back to ``LIKE`` search.

    Create and backfill run in one transaction, so a failure part-way leaves no
    half-built table and the next startup retries cleanly.
    """
    if not fts5_trigram_available(conn):
        return False
    if _index_exists(conn):
        return True
    with conn:
        conn.execute(_CREATE_SQL)
        for row in conn.execute(
            "SELECT id, project_id, title, content, attachments FROM notes"
        ).fetchall():
            _insert_note_rows(
                conn, row["project_id"], row["id"], row["title"],
                row["content"], row["attachments"],
            )
    return True


def index_available() -> bool:
    """True if the FTS index table exists; the flag callers use to pick FTS over LIKE."""
    with db_connection() as conn:
        return _index_exists(conn)


def _attachment_texts(attachments_json: str) -> list[tuple[str, str]]:
    """``(attachment name, extracted text)`` for every attachment with readable text.

    Only ``text_status == "extracted"`` attachments carry text; others (images,
    unsupported, failed, empty) contribute no row. A missing or unreadable sibling is
    skipped rather than raised — an old or hand-removed file must not break indexing
    (the repair path is project-hub#151).
    """
    out: list[tuple[str, str]] = []
    try:
        entries = json.loads(attachments_json or "[]")
    except (TypeError, json.JSONDecodeError):
        return out
    for att in entries:
        if att.get("text_status") != "extracted":
            continue
        text_path = att.get("text_path")
        if not text_path:
            continue
        try:
            text = Path(text_path).read_text(encoding="utf-8")
        except OSError:
            continue
        name = att.get("name") or Path(text_path).name
        out.append((name, text))
    return out


def _insert_note_rows(
    conn: sqlite3.Connection,
    project_id: int,
    note_id: int,
    title: str,
    content: str,
    attachments_json: str,
) -> None:
    """Insert the note row plus one row per extracted attachment. Assumes the note's
    existing rows were already deleted (see :func:`sync_note`) or that the table is fresh
    (backfill)."""
    conn.execute(_INSERT_SQL, (project_id, note_id, "note", "", title, content))
    for name, text in _attachment_texts(attachments_json):
        conn.execute(_INSERT_SQL, (project_id, note_id, "attachment", name, name, text))


def sync_note(note_id: int) -> None:
    """Re-index one note and all its attachments. No-op when the index is absent.

    Deletes the note's current rows and re-inserts them from the live DB state, so it
    serves add, update, attach and remove-attachment alike. If the note no longer exists
    it leaves the rows deleted (equivalent to :func:`remove_note`).
    """
    with db_connection() as conn:
        if not _index_exists(conn):
            return
        row = conn.execute(
            "SELECT id, project_id, title, content, attachments FROM notes WHERE id = ?",
            (note_id,),
        ).fetchone()
        with conn:
            conn.execute(f"DELETE FROM {FTS_TABLE} WHERE note_id = ?", (note_id,))
            if row is not None:
                _insert_note_rows(
                    conn, row["project_id"], row["id"], row["title"],
                    row["content"], row["attachments"],
                )


def remove_note(note_id: int) -> None:
    """Drop a note and its attachment rows from the index. No-op when the index is absent."""
    with db_connection() as conn:
        if not _index_exists(conn):
            return
        with conn:
            conn.execute(f"DELETE FROM {FTS_TABLE} WHERE note_id = ?", (note_id,))


def _fts_query_string(query: str) -> str:
    """Turn arbitrary user input into one quoted FTS5 phrase.

    Wrapping the whole query in double quotes (with any inner ``"`` doubled) means special
    characters — ``"``, ``*``, ``OR``, ``NEAR`` — are matched literally instead of parsed
    as FTS5 query syntax, so user input can never raise a syntax error. With the trigram
    tokenizer a phrase match is a contiguous-substring match, which mirrors the old
    ``LIKE %query%`` semantics.
    """
    return '"' + query.replace('"', '""') + '"'


def search_index_rows(query: str, project_id: int = 0) -> list[dict]:
    """Low-level trigram match: the rows of the index a query hits.

    Returns ``[{"note_id", "source_type", "source_ref"}, ...]`` for ``query``, optionally
    scoped to one project (``0`` = all). Empty for a blank query or when the index is
    absent. This is the retrieval primitive; ranking, snippets and the public search API
    build on it in project-hub#152.
    """
    if not query.strip():
        return []
    match = _fts_query_string(query)
    with db_connection() as conn:
        if not _index_exists(conn):
            return []
        if project_id:
            rows = conn.execute(
                f"SELECT note_id, source_type, source_ref FROM {FTS_TABLE}"
                f" WHERE {FTS_TABLE} MATCH ? AND project_id = ?",
                (match, project_id),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT note_id, source_type, source_ref FROM {FTS_TABLE}"
                f" WHERE {FTS_TABLE} MATCH ?",
                (match,),
            ).fetchall()
        return [dict(r) for r in rows]
