"""Tests for the project coverage tool (project-hub#154)."""
from __future__ import annotations

import json

import pytest
from tools.coverage import project_coverage
from tools.db import db_connection
from tools.notes import add_note
from tools.projects import create_project


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr("tools.projects.get_docs_root", lambda: tmp_path)
    return create_project("Coverage Project")


def _set_attachments(note_id: int, attachments: list[dict]) -> None:
    with db_connection() as conn:
        with conn:
            conn.execute(
                "UPDATE notes SET attachments = ? WHERE id = ?",
                (json.dumps(attachments), note_id),
            )


# A spread of statuses that matches the acceptance fixture: one image, one failed
# extraction, one unknown-status legacy entry — plus an extracted and an empty one.
_MIXED_ATTACHMENTS = [
    {"name": "photo.png", "path": "/a/photo.png", "sha256": "1" * 64,
     "text_status": "image", "text_path": None},
    {"name": "broken.pdf", "path": "/a/broken.pdf", "sha256": "2" * 64,
     "text_status": "failed", "text_path": None},
    {"name": "legacy.bin", "path": "/a/legacy.bin"},  # no text_status key -> unknown
    {"name": "deck.pdf", "path": "/a/deck.pdf", "sha256": "4" * 64,
     "text_status": "extracted", "text_path": "/a/deck.pdf.md"},
    {"name": "blank.txt", "path": "/a/blank.txt", "sha256": "5" * 64,
     "text_status": "empty", "text_path": None},
]


def test_coverage_numbers_match_ground_truth(project):
    note = add_note(project["id"], "N1", "body")
    _set_attachments(note["id"], _MIXED_ATTACHMENTS)

    cov = project_coverage(project["id"])

    assert cov["notes"]["total"] == 1
    att = cov["attachments"]
    assert att["total"] == 5
    assert att["with_text"] == 1          # the extracted one
    assert att["empty"] == 1              # the empty one
    assert att["not_readable"] == 3       # image + failed + unknown
    assert att["by_status"]["image"] == 1
    assert att["by_status"]["failed"] == 1
    assert att["by_status"]["unknown"] == 1
    assert att["by_status"]["extracted"] == 1
    assert att["by_status"]["empty"] == 1


def test_coverage_not_readable_files_are_named(project):
    note = add_note(project["id"], "Decisions Mail", "body")
    _set_attachments(note["id"], _MIXED_ATTACHMENTS)

    cov = project_coverage(project["id"])
    names = {f["name"] for f in cov["not_readable_files"]}
    assert names == {"photo.png", "broken.pdf", "legacy.bin"}
    # Each carries its owning note so a skill can say where it is.
    assert all(f["note_title"] == "Decisions Mail" for f in cov["not_readable_files"])


def test_coverage_line_is_ready_to_print(project):
    note = add_note(project["id"], "N1", "body")
    _set_attachments(note["id"], _MIXED_ATTACHMENTS)

    line = project_coverage(project["id"])["line"]
    assert "Abdeckung:" in line
    assert "1 Notiz durchsucht" in line  # singular for one note
    assert "1 Anhang mit lesbarem Text" in line  # singular for one attachment
    assert "3 Anhänge nicht lesbar" in line  # plural for three
    # non-readable count and breakdown are mentioned
    assert "nicht lesbar" in line.lower()
    assert "image" in line and "failed" in line and "unknown" in line


def test_coverage_empty_project_has_no_not_readable(project):
    cov = project_coverage(project["id"])
    assert cov["notes"]["total"] == 0
    assert cov["attachments"]["total"] == 0
    assert cov["attachments"]["not_readable"] == 0
    assert cov["not_readable_files"] == []


def test_coverage_counts_ocr_separately(project):
    # OCR text is readable but unverified: counted as `ocr`, never as `with_text`
    # (verified) and never as `not_readable` (project-hub#167).
    note = add_note(project["id"], "N1", "body")
    _set_attachments(note["id"], [
        {"name": "deck.pdf", "path": "/a/deck.pdf", "sha256": "4" * 64,
         "text_status": "extracted", "text_path": "/a/deck.pdf.md"},
        {"name": "shot.png", "path": "/a/shot.png", "sha256": "7" * 64,
         "text_status": "ocr", "text_path": "/a/shot.png.ocr.md"},
    ])

    att = project_coverage(project["id"])["attachments"]

    assert att["total"] == 2
    assert att["with_text"] == 1        # the extracted one only
    assert att["ocr"] == 1              # the OCR one
    assert att["not_readable"] == 0     # OCR is readable
    assert att["by_status"]["ocr"] == 1


def test_coverage_line_mentions_ocr(project):
    note = add_note(project["id"], "N1", "body")
    _set_attachments(note["id"], [
        {"name": "shot.png", "path": "/a/shot.png", "sha256": "7" * 64,
         "text_status": "ocr", "text_path": "/a/shot.png.ocr.md"},
    ])

    line = project_coverage(project["id"])["line"]
    assert "OCR" in line
    assert "1 Anhang mit OCR-Text" in line


def test_coverage_project_not_found():
    assert "error" in project_coverage(999999)


def test_coverage_line_plural_forms(project):
    """Plural for 0 and >1 — these strings are unchanged by the singular fix and only guard
    that zero and many stay plural; the singular cases are guarded below."""
    for i in range(2):
        add_note(project["id"], f"N{i}", "body")
    line = project_coverage(project["id"])["line"]
    assert "2 Notizen durchsucht" in line
    assert "0 Anhänge mit lesbarem Text" in line
    assert "0 Anhänge nicht lesbar" in line


def test_coverage_line_singular_unreadable(project):
    """Exactly one unreadable attachment renders the singular "1 Anhang nicht lesbar"."""
    note = add_note(project["id"], "N1", "body")
    _set_attachments(note["id"], [
        {"name": "scan.png", "path": "/a/scan.png", "sha256": "9" * 64,
         "text_status": "image", "text_path": None},
    ])
    line = project_coverage(project["id"])["line"]
    assert "1 Notiz durchsucht" in line
    assert "0 Anhänge mit lesbarem Text" in line
    assert "1 Anhang nicht lesbar (image: 1)" in line


@pytest.mark.fts
def test_coverage_index_mode_counts_indexed_notes(project, tmp_path):
    n1 = add_note(project["id"], "N1", "a")
    add_note(project["id"], "N2", "b")
    # An extracted attachment adds its own FTS row (source_type "attachment"); it must not
    # be counted as an indexed note.
    text_file = tmp_path / "deck.pdf.md"
    text_file.write_text("attachment text", encoding="utf-8")
    _set_attachments(n1["id"], [
        {"name": "deck.pdf", "path": str(tmp_path / "deck.pdf"), "sha256": "4" * 64,
         "text_status": "extracted", "text_path": str(text_file)},
    ])
    from tools.search_index import sync_note
    sync_note(n1["id"])
    with db_connection() as conn:
        rows = conn.execute(
            "SELECT COUNT(*) FROM search_index WHERE project_id = ?", (project["id"],)
        ).fetchone()[0]
    assert rows == 3  # 2 note rows + 1 attachment row

    cov = project_coverage(project["id"])
    assert cov["search_mode"] == "index"
    assert cov["notes"]["indexed"] == 2  # note rows only, not the attachment row


def test_coverage_like_mode_reports_zero_indexed(project, monkeypatch):
    # Simulate a SQLite build without FTS5/trigram: the probe is cached per process,
    # so forcing it False makes index_available() false and the search fall back to LIKE.
    monkeypatch.setattr("tools.search_index._capable", False)
    add_note(project["id"], "N1", "a")
    cov = project_coverage(project["id"])
    assert cov["search_mode"] == "like"
    assert cov["notes"]["indexed"] == 0
    assert "LIKE" in cov["line"]
