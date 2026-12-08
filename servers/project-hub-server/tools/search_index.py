"""SQLite FTS5 full-text index over notes and extracted attachment text (project-hub#150).

A single FTS5 virtual table with the ``trigram`` tokenizer indexes every note (title +
content) and every attachment whose text was successfully extracted
(``text_status == "extracted"``). Trigram lets a substring query match a compound word —
"Kuendigung" finds "Kuendigungsfrist" — which the default tokenizer cannot.

The index is kept in sync by the write paths (``sync_note`` / ``remove_note`` /
``remove_project``, called from notes.py, attachments.py, projects.py and transfer.py) and
built once at startup for databases that predate it (``ensure_index``, called from
``db.init_db``).

Fail-closed: the index is only used when this SQLite build supports FTS5 with the trigram
tokenizer (SQLite >= 3.34) *and* the table exists. Otherwise — including a database built
on another machine and opened here with an older SQLite — :func:`index_available` returns
``False``, the sync hooks are no-ops, and callers keep using the old ``LIKE`` search
(search.py; reported to the user by project-hub#154). Index maintenance is best-effort: a
failure to update the index is reported on stderr and never fails the note or attachment
write that triggered it. An index that misses a write — because it failed, or because a
shared database was edited on a machine that cannot use the index — is marked stale in an
ordinary table (``META_TABLE``), is not served while stale, and is rebuilt at the next start
on a capable machine.

One FTS5 row per source:

=========== =========== ============ ============== =============== =================
project_id  note_id     source_type  source_ref     title           text
=========== =========== ============ ============== =============== =================
project     owning note ``note``     ``''``         note title      note content
project     owning note ``attachment`` file name    file name       extracted text
=========== =========== ============ ============== =============== =================

``project_id``/``note_id``/``source_type``/``source_ref`` are ``UNINDEXED`` (stored and
filterable, but not tokenised), so only ``title`` and ``text`` are searchable.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Callable, Optional

from .db import db_connection
from .ocr_format import strip_ocr_header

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

# An ordinary table (usable on every SQLite build) that records when the index fell behind
# the notes: a write happened where the index could not be updated — on a machine whose
# SQLite cannot use it (shared database in a sync folder) or because an index write failed.
# A stale index is never served; the next start on a capable machine rebuilds it.
META_TABLE = "search_index_meta"
_META_SQL = f"CREATE TABLE IF NOT EXISTS {META_TABLE} (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
_STALE_KEY = "stale"

# Result of the FTS5/trigram capability probe, cached for the process: the SQLite build
# cannot change while the server runs. None = not probed yet.
_capable: Optional[bool] = None


def _warn(message: str) -> None:
    print(f"[project-hub] WARNING: {message}", file=sys.stderr)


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


def _fts_capable(conn: sqlite3.Connection) -> bool:
    global _capable
    if _capable is None:
        _capable = fts5_trigram_available(conn)
    return _capable


def _index_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (FTS_TABLE,)
    ).fetchone()
    return row is not None


def _is_stale(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute(
            f"SELECT value FROM {META_TABLE} WHERE key = ?", (_STALE_KEY,)
        ).fetchone()
    except sqlite3.OperationalError:
        return False  # no meta table yet: nothing was ever recorded as missed
    return row is not None and row[0] == "1"


def _mark_stale() -> None:
    """Record that the index missed a write, so it is not served until rebuilt."""
    try:
        with db_connection() as conn:
            if not _index_exists(conn):
                return  # no index to fall behind; a later build starts from the notes
            with conn:
                conn.execute(_META_SQL)
                conn.execute(
                    f"INSERT OR REPLACE INTO {META_TABLE} (key, value) VALUES (?, '1')",
                    (_STALE_KEY,),
                )
    except sqlite3.Error as exc:
        _warn(f"could not record that the full-text index is out of date: {exc}")


def _index_usable(conn: sqlite3.Connection) -> bool:
    """The index can be read and written here and is current: FTS5/trigram is supported by
    this SQLite build, the table exists, and no write was missed. A table created elsewhere
    with a newer SQLite is present but unusable on an older build, and an index that missed
    writes would give incomplete answers, so table presence alone is not enough."""
    return _fts_capable(conn) and _index_exists(conn) and not _is_stale(conn)


def ensure_index(conn: sqlite3.Connection) -> bool:
    """Create the FTS index and backfill it from existing notes, once. Idempotent.

    Called from :func:`db.init_db` with the connection it already holds. Returns ``True``
    when the index is present afterwards (just built or already there), ``False`` when
    FTS5/trigram is unavailable or the build failed; the plugin then falls back to ``LIKE``
    search, and startup never fails because of the index.

    An index marked stale (it missed writes, see ``META_TABLE``) is dropped and rebuilt
    here, and the mark cleared in the same transaction.

    Create and backfill run inside one explicit transaction (``BEGIN`` before the
    ``CREATE``: the sqlite3 module would otherwise run the DDL in autocommit mode). A
    failure part-way rolls back both, and the table is dropped as a second safeguard, so no
    empty, half-built table can make a later start skip the backfill. The next startup
    retries.
    """
    conn.execute(_META_SQL)  # an ordinary table, created on every SQLite build
    conn.commit()
    if not _fts_capable(conn):
        return False
    if _index_exists(conn) and not _is_stale(conn):
        return True
    if conn.in_transaction:
        conn.commit()
    try:
        conn.execute("BEGIN")
        conn.execute(f"DROP TABLE IF EXISTS {FTS_TABLE}")
        conn.execute(f"DELETE FROM {META_TABLE} WHERE key = ?", (_STALE_KEY,))
        conn.execute(_CREATE_SQL)
        for row in conn.execute(
            "SELECT id, project_id, title, content, attachments FROM notes"
        ).fetchall():
            _insert_note_rows(
                conn, row["project_id"], row["id"], row["title"],
                row["content"], row["attachments"],
            )
        conn.commit()
    except Exception as exc:
        conn.rollback()
        _warn(f"full-text index build failed, falling back to LIKE search: {exc}")
        try:
            conn.execute(f"DROP TABLE IF EXISTS {FTS_TABLE}")
            conn.commit()
        except sqlite3.Error:
            pass
        return False
    return True


def index_available() -> bool:
    """True if the FTS index can be used here; the flag callers use to pick FTS over LIKE."""
    with db_connection() as conn:
        return _index_usable(conn)


def count_indexed_notes(project_id: int) -> int:
    """How many of a project's notes are present in the full-text index (project-hub#154).

    Returns ``0`` when the index is not usable here (an older SQLite build, no table, or a
    stale index) — the search then falls back to ``LIKE`` over note title/content, so no note
    is served from the index. Counts only ``note`` rows, not the per-attachment rows.
    """
    with db_connection() as conn:
        if not _index_usable(conn):
            return 0
        row = conn.execute(
            f"SELECT COUNT(*) FROM {FTS_TABLE} WHERE project_id = ? AND source_type = 'note'",
            (project_id,),
        ).fetchone()
    return int(row[0]) if row else 0


# Attachment reading statuses whose text is indexed. ``extracted`` is verified text;
# ``ocr`` is machine OCR text (project-hub#167), indexed too but flagged in results via a
# distinct source_type so search and coverage can label it as OCR, never verified.
_INDEXED_STATUSES = ("extracted", "ocr")

# The FTS ``source_type`` written for an OCR attachment row. A distinct value (not a new
# column) keeps OCR identifiable without an index-schema migration; search.py normalises it
# back to "attachment" for callers and sets ``is_ocr``.
SOURCE_TYPE_OCR = "attachment_ocr"


def _attachment_texts(attachments_json: str) -> list[tuple[str, str, str]]:
    """``(attachment name, text, text_status)`` for every attachment with readable text.

    Only ``extracted`` (verified) and ``ocr`` (machine OCR, project-hub#167) attachments
    carry text; others (images, unsupported, failed, empty) contribute no row. A missing or
    unreadable sibling is skipped rather than raised — an old or hand-removed file must not
    break indexing (the repair path is project-hub#151). Text that is not valid UTF-8 (e.g. a
    CP1252-encoded ``.md`` attachment, whose text path is the file itself) is indexed with
    replacement characters instead of failing.
    """
    out: list[tuple[str, str, str]] = []
    try:
        entries = json.loads(attachments_json or "[]")
    except (TypeError, json.JSONDecodeError):
        return out
    for att in entries:
        status = att.get("text_status")
        if status not in _INDEXED_STATUSES:
            continue
        text_path = att.get("text_path")
        if not text_path:
            continue
        try:
            text = Path(text_path).read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue
        if status == "ocr":
            # Index only the recognised text; the generated header's boilerplate would make
            # every OCR'd image a hit for words like "verified" or "image".
            text = strip_ocr_header(text)
        name = att.get("name") or Path(text_path).name
        out.append((name, text, status))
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
    for name, text, status in _attachment_texts(attachments_json):
        source_type = SOURCE_TYPE_OCR if status == "ocr" else "attachment"
        conn.execute(_INSERT_SQL, (project_id, note_id, source_type, name, name, text))


def _write_index(what: str, action: Callable[[sqlite3.Connection], object]) -> None:
    """Apply one index change, best-effort, and never let it fail the caller's write.

    When the index exists but cannot be kept current here — this SQLite build cannot use
    it, it is already stale, or the change itself fails — the index is marked stale
    (:func:`_mark_stale`): it then is not served until the next start rebuilds it, rather
    than silently answering from data that misses this write.
    """
    missed = False
    try:
        with db_connection() as conn:
            if _index_usable(conn):
                with conn:
                    action(conn)
                return
            missed = _index_exists(conn)
    except sqlite3.Error as exc:
        _warn(f"could not update the full-text index ({what}): {exc}")
        missed = True
    if missed:
        _mark_stale()


def sync_note(note_id: int) -> None:
    """Re-index one note and all its attachments.

    Deletes the note's current rows and re-inserts them from the live DB state, so it
    serves add, update, attach and remove-attachment alike. If the note no longer exists
    it leaves the rows deleted (equivalent to :func:`remove_note`). Best-effort: see
    :func:`_write_index`.
    """
    def action(conn: sqlite3.Connection) -> None:
        row = conn.execute(
            "SELECT id, project_id, title, content, attachments FROM notes WHERE id = ?",
            (note_id,),
        ).fetchone()
        conn.execute(f"DELETE FROM {FTS_TABLE} WHERE note_id = ?", (note_id,))
        if row is not None:
            _insert_note_rows(
                conn, row["project_id"], row["id"], row["title"],
                row["content"], row["attachments"],
            )

    _write_index(f"note {note_id}", action)


def remove_note(note_id: int) -> None:
    """Drop a note and its attachment rows from the index. Best-effort: see
    :func:`_write_index`."""
    _write_index(
        f"remove note {note_id}",
        lambda conn: conn.execute(f"DELETE FROM {FTS_TABLE} WHERE note_id = ?", (note_id,)),
    )


def remove_project(project_id: int) -> None:
    """Drop every row of a project from the index. Needed because deleting a project
    removes its notes through ``ON DELETE CASCADE``, which never reaches the FTS table.
    Best-effort: see :func:`_write_index`."""
    _write_index(
        f"remove project {project_id}",
        lambda conn: conn.execute(f"DELETE FROM {FTS_TABLE} WHERE project_id = ?", (project_id,)),
    )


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
    scoped to one project (``0`` = all). Empty for a blank query, when the index is not
    usable, or when the query fails. Ranking, snippets and the public search API build on
    the same table in search.py.
    """
    if not query.strip():
        return []
    match = _fts_query_string(query)
    try:
        with db_connection() as conn:
            if not _index_usable(conn):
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
    except sqlite3.OperationalError as exc:
        _warn(f"full-text index query failed: {exc}")
        return []
    return [dict(r) for r in rows]
