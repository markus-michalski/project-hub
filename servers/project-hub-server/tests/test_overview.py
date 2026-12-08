"""Tests for the generated per-project overview file (project-hub#153)."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest
from tools import overview as overview_module
from tools.attachments import attach_file, attach_files, remove_attachment
from tools.db import db_connection
from tools.notes import add_note, delete_note, update_note
from tools.overview import (
    OVERVIEW_FILENAME,
    _render_overview,
    generate_overview,
    regenerate_overview,
)
from tools.projects import create_project

# Same OS-correct, resolved temp root the attachment tests use for the path-traversal
# home boundary (see test_attachments.py for why .resolve() matters on Windows).
_HOME = Path(tempfile.gettempdir()).resolve()


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr("tools.projects.get_docs_root", lambda: tmp_path)
    return create_project("Overview Project")


def _overview_path(project: dict) -> Path:
    return Path(project["docs_path"]) / OVERVIEW_FILENAME


def _set_attachments(note_id: int, attachments: list[dict]) -> None:
    with db_connection() as conn:
        with conn:
            conn.execute(
                "UPDATE notes SET attachments = ? WHERE id = ?",
                (json.dumps(attachments), note_id),
            )


def _clear_docs_path(project_id: int) -> None:
    with db_connection() as conn:
        with conn:
            conn.execute("UPDATE projects SET docs_path = '' WHERE id = ?", (project_id,))


# --- _render_overview (pure, no disk) -------------------------------------------------

def _note(note_id: int, title: str, note_type: str, created_at: str, attachments: list[dict]):
    return {
        "id": note_id,
        "title": title,
        "type": note_type,
        "created_at": created_at,
        "file_path": f"/docs/misc/{note_id}.md",
        "attachments": json.dumps(attachments),
    }


def test_render_lists_every_note_and_attachment_with_paths():
    project = {"name": "Demo", "slug": "demo"}
    notes = [
        _note(1, "Kickoff", "meeting-notes", "2026-01-01 10:00:00", [
            {"name": "deck.pdf", "path": "/docs/attachments/deck.pdf",
             "sha256": "a" * 64, "text_status": "extracted",
             "text_path": "/docs/attachments/deck.pdf.md"},
        ]),
        _note(2, "Mail", "email", "2026-01-02 09:00:00", []),
    ]
    md = _render_overview(project, notes)

    assert "Kickoff" in md
    assert "Mail" in md
    assert "deck.pdf" in md
    # paths are included
    assert "/docs/attachments/deck.pdf" in md
    assert "/docs/misc/1.md" in md


def test_render_shows_ocr_status_and_not_under_not_readable():
    # OCR text is readable: it must appear with status `ocr` in the attachment table and
    # in the status breakdown, never under "Nicht lesbar" (project-hub#167).
    notes = [_note(1, "Screenshot", "note", "2026-01-01 10:00:00", [
        {"name": "shot.png", "path": "/docs/attachments/shot.png",
         "sha256": "c" * 64, "text_status": "ocr",
         "text_path": "/docs/attachments/shot.png.ocr.md"},
    ])]
    md = _render_overview({"name": "Demo", "slug": "demo"}, notes)

    assert "shot.png" in md
    assert "ocr" in md                                   # status rendered
    # The "Nicht lesbar (N)" section must report zero and not list the OCR image.
    assert "## Nicht lesbar (0)" in md


def test_render_has_do_not_edit_banner():
    md = _render_overview({"name": "Demo", "slug": "demo"}, [])
    low = md.lower()
    assert "generated" in low
    assert "do not edit" in low
    # The banner names the real on-demand trigger, not the unrelated HTML /report skill.
    assert "tool_generate_overview" in md
    assert "/report" not in md


def test_render_empty_not_readable_message_without_attachments():
    md = _render_overview({"name": "Demo", "slug": "demo"}, [])
    assert "Keine Anhänge vorhanden." in md
    assert "Bild-freier" not in md


def test_render_empty_not_readable_message_with_readable_attachments():
    notes = [_note(1, "N1", "note", "2026-01-01 10:00:00", [
        {"name": "ok.md", "path": "/a/ok.md", "sha256": "5" * 64,
         "text_status": "extracted", "text_path": "/a/ok.md"},
    ])]
    md = _render_overview({"name": "Demo", "slug": "demo"}, notes)
    assert "Keine — alle Anhänge konnten gelesen werden oder enthalten keinen Text." in md


def test_render_not_readable_section_counts_and_lists():
    project = {"name": "Demo", "slug": "demo"}
    notes = [
        _note(1, "N1", "note", "2026-01-01 10:00:00", [
            {"name": "photo.png", "path": "/a/photo.png", "sha256": "1" * 64,
             "text_status": "image", "text_path": None},
            {"name": "broken.pdf", "path": "/a/broken.pdf", "sha256": "2" * 64,
             "text_status": "failed", "text_path": None},
            {"name": "weird.xyz", "path": "/a/weird.xyz", "sha256": "3" * 64,
             "text_status": "unsupported", "text_path": None},
            # Legacy entry: no text_status key at all -> counted as "unknown".
            {"name": "legacy.bin", "path": "/a/legacy.bin"},
            # Readable: must NOT appear in the not-readable section.
            {"name": "ok.md", "path": "/a/ok.md", "sha256": "5" * 64,
             "text_status": "extracted", "text_path": "/a/ok.md"},
        ]),
    ]
    md = _render_overview(project, notes)

    # A dedicated section, before the full note/attachment listing.
    assert "Nicht lesbar" in md
    nr_idx = md.index("Nicht lesbar")
    notes_idx = md.index("## Notizen")
    assert nr_idx < notes_idx

    # Per-status counts are shown.
    for status in ("image", "failed", "unsupported", "unknown"):
        assert status in md

    # The four non-readable files are named in the not-readable section; the readable
    # one is not (it still appears later in the attachment listing).
    section = md[nr_idx:notes_idx]
    # Exact counts: header total and the per-status breakdown.
    assert "## Nicht lesbar (4)" in md
    assert "Nach Status: failed: 1, image: 1, unknown: 1, unsupported: 1" in section
    assert "photo.png" in section
    assert "broken.pdf" in section
    assert "weird.xyz" in section
    assert "legacy.bin" in section
    assert "ok.md" not in section


def test_render_marks_duplicate_attachments_both_entries():
    same = "d" * 64
    project = {"name": "Demo", "slug": "demo"}
    notes = [
        _note(1, "N1", "note", "2026-01-01 10:00:00", [
            {"name": "a.pdf", "path": "/a/a.pdf", "sha256": same,
             "text_status": "extracted", "text_path": "/a/a.pdf.md"},
        ]),
        _note(2, "N2", "note", "2026-01-02 10:00:00", [
            {"name": "a-2.pdf", "path": "/a/a-2.pdf", "sha256": same,
             "text_status": "extracted", "text_path": "/a/a-2.pdf.md"},
            {"name": "unique.pdf", "path": "/a/unique.pdf", "sha256": "u" * 64,
             "text_status": "extracted", "text_path": "/a/unique.pdf.md"},
        ]),
    ]
    md = _render_overview(project, notes)
    # The short hash group marker appears for both entries (one per attachment row).
    assert md.count(f"Dup {same[:8]}") == 2
    # A file with a unique hash is not marked as a duplicate.
    unique_row = next(line for line in md.splitlines() if "| unique.pdf |" in line)
    assert "Dup" not in unique_row
    assert "| — |" in unique_row


def test_render_escapes_pipe_in_cells():
    project = {"name": "Demo", "slug": "demo"}
    notes = [_note(1, "A | B", "note", "2026-01-01 10:00:00", [])]
    md = _render_overview(project, notes)
    assert r"A \| B" in md
    assert "A | B" not in md.replace(r"A \| B", "")


def test_render_flattens_newlines_in_cells():
    project = {"name": "Demo", "slug": "demo"}
    notes = [_note(1, "Line1\nLine2\rLine3", "note", "2026-01-01 10:00:00", [
        {"name": "multi\nline.pdf", "path": "/a/x.pdf", "sha256": "7" * 64,
         "text_status": "failed", "text_path": None},
    ])]
    md = _render_overview(project, notes)
    assert "Line1 Line2 Line3" in md
    assert "multi line.pdf" in md
    # Every table row stays on one line: no row is split by a raw newline/CR.
    assert "\r" not in md
    for line in md.splitlines():
        if line.startswith("|"):
            assert line.endswith("|")


def test_render_is_deterministic():
    project = {"name": "Demo", "slug": "demo"}
    notes = [
        _note(2, "Later", "note", "2026-01-02 10:00:00", [
            {"name": "x.pdf", "path": "/a/x.pdf", "sha256": "9" * 64,
             "text_status": "extracted", "text_path": "/a/x.pdf.md"},
        ]),
        _note(1, "Earlier", "note", "2026-01-01 10:00:00", []),
    ]
    first = _render_overview(project, notes)
    second = _render_overview(project, notes)
    assert first == second
    # No volatile timestamp in the body (that would break determinism).
    assert "generated" in first.lower()


# --- generate_overview (writes to disk) -----------------------------------------------

def test_generate_writes_file_and_counts(project):
    note = add_note(project["id"], "Hello", "World")
    other = add_note(project["id"], "Second", "body")
    _set_attachments(other["id"], [
        {"name": "a.pdf", "path": "/a/a.pdf", "sha256": "1" * 64,
         "text_status": "extracted", "text_path": "/a/a.pdf.md"},
        {"name": "b.png", "path": "/a/b.png", "sha256": "2" * 64,
         "text_status": "image", "text_path": None},
    ])
    result = generate_overview(project["id"])

    assert result["written"] is True
    assert result["notes"] == 2
    assert result["attachments"] == 2
    path = _overview_path(project)
    assert Path(result["path"]) == path
    assert path.exists()
    assert note["title"] in path.read_text(encoding="utf-8")


def test_generate_no_docs_path_is_a_clear_message_not_a_crash(project):
    _clear_docs_path(project["id"])
    result = generate_overview(project["id"])
    assert result["written"] is False
    assert "docs_path" in result["reason"]


def test_generate_project_not_found():
    result = generate_overview(999999)
    assert "error" in result


def test_generate_is_idempotent_and_leaves_other_files_alone(project):
    add_note(project["id"], "Hello", "World")
    sentinel = Path(project["docs_path"]) / "keep.txt"
    sentinel.write_text("do not touch", encoding="utf-8")

    generate_overview(project["id"])
    first = _overview_path(project).read_bytes()
    generate_overview(project["id"])
    second = _overview_path(project).read_bytes()

    assert first == second  # same input -> same bytes
    assert sentinel.read_text(encoding="utf-8") == "do not touch"


def test_generate_written_file_is_utf8(project):
    add_note(project["id"], "Gürtel → Prüfung", "Inhalt mit Umlauten: äöü")
    generate_overview(project["id"])
    raw = _overview_path(project).read_bytes()
    raw.decode("utf-8")  # must not raise


# --- regeneration triggers ------------------------------------------------------------

def test_add_note_regenerates_overview(project):
    add_note(project["id"], "Triggered", "by add_note")
    path = _overview_path(project)
    assert path.exists()
    assert "Triggered" in path.read_text(encoding="utf-8")


def test_update_note_regenerates_overview(project):
    note = add_note(project["id"], "Old Title", "body")
    update_note(note["id"], title="New Title")
    text = _overview_path(project).read_text(encoding="utf-8")
    assert "New Title" in text
    assert "Old Title" not in text


def test_delete_note_regenerates_overview(project):
    note = add_note(project["id"], "Doomed", "body")
    delete_note(note["id"])
    text = _overview_path(project).read_text(encoding="utf-8")
    assert "Doomed" not in text


def test_attach_and_remove_regenerate_overview(project, tmp_path):
    note = add_note(project["id"], "WithFile", "body")
    img = tmp_path / "pic.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 50)
    attach_file(note["id"], str(img), home_override=_HOME)

    text = _overview_path(project).read_text(encoding="utf-8")
    assert "pic.png" in text

    remove_attachment(note["id"], "pic.png", confirm=True)
    text = _overview_path(project).read_text(encoding="utf-8")
    assert "pic.png" not in text


def test_attach_files_batch_regenerates_overview(project, tmp_path):
    note = add_note(project["id"], "Batch", "body")
    f1 = tmp_path / "first.pdf"
    f2 = tmp_path / "second.png"
    f1.write_bytes(b"one" * 10)
    f2.write_bytes(b"\x89PNG\r\n\x1a\n" + b"1" * 20)
    result = attach_files(note["id"], [str(f1), str(f2)], home_override=_HOME)
    assert len(result["attached"]) == 2

    text = _overview_path(project).read_text(encoding="utf-8")
    assert "first.pdf" in text
    assert "second.png" in text


def test_add_note_with_source_paths_regenerates_once(project, tmp_path, monkeypatch):
    calls: list[int] = []
    real = overview_module.generate_overview
    monkeypatch.setattr(
        overview_module, "generate_overview", lambda pid: calls.append(pid) or real(pid)
    )
    src = tmp_path / "import.pdf"
    src.write_bytes(b"x" * 20)

    add_note(project["id"], "Imported", "body", source_paths=[str(src)], home_override=_HOME)

    assert calls == [project["id"]]  # attach_files regenerated; add_note did not repeat it
    assert "import.pdf" in _overview_path(project).read_text(encoding="utf-8")


def test_add_note_with_only_failed_source_paths_still_regenerates(project, tmp_path):
    add_note(
        project["id"], "Failed import", "body",
        source_paths=[str(tmp_path / "missing.pdf")], home_override=_HOME,
    )
    assert "Failed import" in _overview_path(project).read_text(encoding="utf-8")


def test_regenerate_overview_never_raises_without_docs_path(project):
    _clear_docs_path(project["id"])
    # Best-effort: a trigger must never raise, even with no docs_path.
    regenerate_overview(project["id"])


def test_regenerate_overview_never_raises_for_missing_project():
    regenerate_overview(999999)
