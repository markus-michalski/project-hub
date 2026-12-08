"""Report what a project's search and resume actually cover (project-hub#154).

Search and summaries cannot otherwise tell "not present" from "not searched": a decision
that lived in a four-week-old mail was once answered with "no decision yet". This module
turns coverage into a tool result — how many notes are searched and by which engine, how
many attachments carry readable text, and which attachments could not be read — so a skill
can print it alongside any answer and never claim absence without it.

The numbers reuse the same attachment status vocabulary as the overview (project-hub#153,
tools/overview.py) so the overview file and this tool never disagree.
"""
from __future__ import annotations

from collections import Counter

from .db import db_connection
from .overview import _NOT_READABLE_STATUSES, _safe_attachments, _status_of
from .projects import get_project_by_id
from .search_index import count_indexed_notes, index_available


def project_coverage(project_id: int) -> dict:
    """Coverage numbers for one project.

    Returns ``{"error": ...}`` when the project does not exist, otherwise::

        {
          "notes": {"total": N, "indexed": I},
          "attachments": {
            "total": M, "with_text": W, "ocr": O, "empty": E, "not_readable": K,
            "by_status": {status: count, ...},
          },
          "search_mode": "index" | "like",
          "not_readable_files": [{"note_id", "note_title", "name", "status"}, ...],
          "line": "<ready-to-print German coverage line>",
        }

    ``indexed`` is how many notes the full-text index actually holds for the project; it is
    ``0`` and ``search_mode`` is ``"like"`` when the index cannot be used here, so the line
    never implies index coverage that is not there. ``with_text`` counts ``extracted``
    (verified) attachments; ``ocr`` counts machine-OCR'd images (project-hub#167), readable
    but unverified, and is kept apart from ``with_text`` for exactly that reason;
    ``not_readable`` counts ``image``/``failed``/``unsupported``/``unknown`` (a legacy entry
    without a status is ``unknown``); ``empty`` (read but no text) is none of these.
    """
    project = get_project_by_id(project_id)
    if project is None:
        return {"error": f"Project {project_id} not found"}

    with db_connection() as conn:
        rows = conn.execute(
            "SELECT id, title, attachments FROM notes WHERE project_id = ?", (project_id,)
        ).fetchall()
    notes = [dict(r) for r in rows]

    by_status: Counter = Counter()
    not_readable_files: list[dict] = []
    with_text = 0
    ocr = 0
    empty = 0
    total_attachments = 0
    for note in notes:
        for att in _safe_attachments(note["attachments"]):
            total_attachments += 1
            status = _status_of(att)
            by_status[status] += 1
            if status == "extracted":
                with_text += 1
            elif status == "ocr":
                ocr += 1
            elif status == "empty":
                empty += 1
            if status in _NOT_READABLE_STATUSES:
                not_readable_files.append({
                    "note_id": note["id"],
                    "note_title": note.get("title") or "",
                    "name": att.get("name") or "",
                    "status": status,
                })

    not_readable = len(not_readable_files)
    mode = "index" if index_available() else "like"
    indexed = count_indexed_notes(project_id)
    line = _coverage_line(len(notes), mode, with_text, ocr, not_readable, by_status)

    return {
        "notes": {"total": len(notes), "indexed": indexed},
        "attachments": {
            "total": total_attachments,
            "with_text": with_text,
            "ocr": ocr,
            "empty": empty,
            "not_readable": not_readable,
            "by_status": dict(sorted(by_status.items())),
        },
        "search_mode": mode,
        "not_readable_files": not_readable_files,
        "line": line,
    }


def _coverage_line(
    total_notes: int, mode: str, with_text: int, ocr: int, not_readable: int, by_status: Counter
) -> str:
    """A single German line a skill prints verbatim under search/resume output."""
    mode_label = "Volltextindex" if mode == "index" else "LIKE-Fallback, Index nicht verfügbar"
    parts = [
        f"{_count(total_notes, 'Notiz', 'Notizen')} durchsucht ({mode_label})",
        f"{_count(with_text, 'Anhang', 'Anhänge')} mit lesbarem Text",
    ]
    if ocr:
        # Only mention OCR when there is any, so projects without it keep the old line.
        parts.append(f"{_count(ocr, 'Anhang', 'Anhänge')} mit OCR-Text (maschinell, ungeprüft)")
    unreadable = f"{_count(not_readable, 'Anhang', 'Anhänge')} nicht lesbar"
    if not_readable:
        detail = ", ".join(
            f"{status}: {by_status[status]}"
            for status in _NOT_READABLE_STATUSES
            if by_status.get(status)
        )
        unreadable += f" ({detail})"
    parts.append(unreadable)
    return "Abdeckung: " + "; ".join(parts) + "."


def _count(n: int, singular: str, plural: str) -> str:
    """``n`` with the German singular for exactly one, else the plural ("0 Anhänge")."""
    return f"{n} {singular if n == 1 else plural}"
