"""Full-text search across notes and contacts."""
from __future__ import annotations

import sqlite3
import sys

from .db import db_connection
from .search_index import FTS_TABLE, SOURCE_TYPE_OCR, _fts_query_string, index_available

# Trigram needs at least 3 characters; shorter queries use the LIKE path instead.
_MIN_TRIGRAM_LEN = 3

# Snippet window in trigram tokens. Trigram tokens overlap by two characters, so a snippet
# edge can land mid-word ("…isk Assessme…"); a generous window keeps enough context.
_SNIPPET_TOKENS = 64


def search_notes(query: str, project_id: int = 0) -> list[dict]:
    """Search notes and extracted attachment text, ranked, with a snippet and source.

    project_id: limit to a specific project (0 = all projects).

    Each result carries the note's columns and ``project_name``/``project_slug`` (unchanged,
    so existing skills keep working) plus:
    - ``source_type``: ``"note"`` when the note's own title/content matched, ``"attachment"``
      when an attachment's extracted text matched;
    - ``attachment_name``: the matching attachment's file name for an attachment hit, else
      ``None``;
    - ``is_ocr``: ``True`` when the match came from machine OCR text of an image
      (``text_status == "ocr"``, project-hub#167) — unverified, may contain errors — and
      ``False`` for note text and verified extracted attachment text;
    - ``snippet``: a short excerpt around the match.

    A note can appear more than once — once per matching source (its own text and each
    matching attachment) — so the source is always precise.

    Leading and trailing whitespace of ``query`` is ignored.

    Ordering is relevance first (bm25), newest note (``created_at``) as the tie-breaker —
    a change from the previous "newest first". A query shorter than three characters, or
    any query when the full-text index is unavailable or cannot be read, uses the previous
    ``LIKE`` substring search over note title/content only, newest first; those results
    carry the same keys (``source_type`` ``"note"``, ``attachment_name`` ``None``).
    """
    stripped = query.strip()
    if not stripped:
        return []
    if len(stripped) < _MIN_TRIGRAM_LEN or not index_available():
        return _search_notes_like(stripped, project_id)
    try:
        return _search_notes_fts(stripped, project_id)
    except sqlite3.OperationalError as exc:
        # Fail-closed at query time too: an index this SQLite build cannot read must never
        # turn a search into a hard error.
        print(f"[project-hub] WARNING: full-text search failed, using LIKE: {exc}", file=sys.stderr)
        return _search_notes_like(stripped, project_id)


def _search_notes_fts(query: str, project_id: int = 0) -> list[dict]:
    match = _fts_query_string(query)
    sql = f"""
        SELECT n.*, p.name AS project_name, p.slug AS project_slug,
               si.source_type AS source_type, si.source_ref AS source_ref,
               snippet({FTS_TABLE}, -1, '', '', '…', {_SNIPPET_TOKENS}) AS snippet
        FROM {FTS_TABLE} si
        JOIN notes n ON n.id = si.note_id
        JOIN projects p ON p.id = n.project_id
        WHERE {FTS_TABLE} MATCH ?{{scope}}
        ORDER BY bm25({FTS_TABLE}), n.created_at DESC, n.id DESC
    """
    with db_connection() as conn:
        if project_id:
            rows = conn.execute(
                sql.format(scope=" AND si.project_id = ?"), (match, project_id)
            ).fetchall()
        else:
            rows = conn.execute(sql.format(scope=""), (match,)).fetchall()

    results: list[dict] = []
    for row in rows:
        result = dict(row)
        source_ref = result.pop("source_ref")
        raw_type = result["source_type"]
        is_ocr = raw_type == SOURCE_TYPE_OCR
        if raw_type in ("attachment", SOURCE_TYPE_OCR):
            # Normalise the OCR marker back to "attachment" so existing skills that branch on
            # source_type keep working; the OCR flag rides along separately (project-hub#167).
            result["source_type"] = "attachment"
            result["attachment_name"] = source_ref
        else:
            result["attachment_name"] = None
        result["is_ocr"] = is_ocr
        results.append(result)
    return results


def _excerpt(text: str, query: str, width: int = 80) -> str:
    """A small context window around the first case-insensitive occurrence of `query`."""
    low_text, low_query = text.lower(), query.lower()
    idx = low_text.find(low_query)
    if idx == -1:
        return text[:width].strip()
    start = max(0, idx - width // 2)
    end = min(len(text), idx + len(query) + width // 2)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return f"{prefix}{text[start:end].strip()}{suffix}"


def _search_notes_like(query: str, project_id: int = 0) -> list[dict]:
    """Substring search over note title/content only (pre-index behaviour), newest first.

    Used for queries shorter than the trigram minimum and whenever the full-text index is
    unavailable. Returns the same keys as the index path, with ``source_type`` ``"note"``
    and ``attachment_name`` ``None``, so callers need not special-case the fallback.
    """
    pattern = f"%{query}%"
    with db_connection() as conn:
        if project_id:
            rows = conn.execute(
                """SELECT n.*, p.name as project_name, p.slug as project_slug
                   FROM notes n
                   JOIN projects p ON p.id = n.project_id
                   WHERE n.project_id = ?
                     AND (n.title LIKE ? OR n.content LIKE ?)
                   ORDER BY n.created_at DESC""",
                (project_id, pattern, pattern),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT n.*, p.name as project_name, p.slug as project_slug
                   FROM notes n
                   JOIN projects p ON p.id = n.project_id
                   WHERE n.title LIKE ? OR n.content LIKE ?
                   ORDER BY n.created_at DESC""",
                (pattern, pattern),
            ).fetchall()

    results: list[dict] = []
    for row in rows:
        result = dict(row)
        result["source_type"] = "note"
        result["attachment_name"] = None
        result["is_ocr"] = False
        source = result["content"] if query.lower() in result["content"].lower() else result["title"]
        result["snippet"] = _excerpt(source, query)
        results.append(result)
    return results


def search_contacts(query: str, project_id: int = 0) -> list[dict]:
    """Search contacts by name, role, email, or company (case-insensitive).

    project_id: limit to a specific project (0 = all projects).
    Returns matching contacts ordered by name.
    """
    if not query.strip():
        return []
    pattern = f"%{query}%"
    with db_connection() as conn:
        if project_id:
            rows = conn.execute(
                """SELECT c.*, p.name as project_name, p.slug as project_slug
                   FROM contacts c
                   JOIN projects p ON p.id = c.project_id
                   WHERE (c.project_id = ? OR c.is_shared = 1)
                     AND (c.name LIKE ? OR c.role LIKE ? OR c.email LIKE ? OR c.company LIKE ?)
                   ORDER BY c.name""",
                (project_id, pattern, pattern, pattern, pattern),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT c.*, p.name as project_name, p.slug as project_slug
                   FROM contacts c
                   JOIN projects p ON p.id = c.project_id
                   WHERE c.name LIKE ? OR c.role LIKE ? OR c.email LIKE ? OR c.company LIKE ?
                   ORDER BY c.name""",
                (pattern, pattern, pattern, pattern),
            ).fetchall()
        return [dict(r) for r in rows]
