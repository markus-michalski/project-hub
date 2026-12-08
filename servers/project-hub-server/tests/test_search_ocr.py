"""Search over OCR'd image attachments (project-hub#167).

OCR text must be findable and marked as OCR (`is_ocr: True`) in results, while verified
extracted text carries `is_ocr: False`. The real rapidocr backend is never installed in
CI, so a fake engine is injected (see test_attachments_ocr.py for the contract).
"""
import tempfile
from pathlib import Path

import pytest
from tools import attachments as attachments_module
from tools.attachments import attach_file
from tools.notes import add_note
from tools.projects import create_project
from tools.search import search_notes

_HOME = Path(tempfile.gettempdir()).resolve()


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr("tools.projects.get_docs_root", lambda: tmp_path)
    return create_project("OCR Search Project")


class _FakeResult:
    def __init__(self, txts, scores):
        self.txts = txts
        self.scores = scores


class _FakeEngine:
    def __init__(self, txts, scores):
        self._txts = txts
        self._scores = scores

    def __call__(self, img, *, use_det=True, use_cls=True, use_rec=True):
        return _FakeResult(self._txts, self._scores)


def _enable_ocr(monkeypatch, txts, scores):
    monkeypatch.setattr(attachments_module, "is_ocr_enabled", lambda: True)
    monkeypatch.setattr(attachments_module, "_ocr_engine", _FakeEngine(txts, scores))
    monkeypatch.setattr(attachments_module, "_ocr_load_attempted", True)


@pytest.mark.fts
def test_ocr_text_is_searchable_and_marked(project, tmp_path, monkeypatch):
    _enable_ocr(monkeypatch, txts=("Teilzahlungsmodell gewaehlt",), scores=(0.96,))
    note = add_note(project["id"], "Screenshot", "no relevant body text")
    img = tmp_path / "shot.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    attach_file(note["id"], str(img), home_override=_HOME)

    results = search_notes("Teilzahlungsmodell")

    assert len(results) == 1
    r = results[0]
    assert r["id"] == note["id"]
    assert r["source_type"] == "attachment"       # normalized for existing skills
    assert r["attachment_name"] == "shot.png"
    assert r["is_ocr"] is True                     # marked as OCR


@pytest.mark.fts
def test_extracted_attachment_is_not_marked_ocr(project, tmp_path):
    note = add_note(project["id"], "Doc note", "body")
    src = tmp_path / "contract.md"
    src.write_text("Entscheidung: Rahmenvertrag unterzeichnet.", encoding="utf-8")
    attach_file(note["id"], str(src), home_override=_HOME)

    results = search_notes("Rahmenvertrag")

    assert len(results) == 1
    r = results[0]
    assert r["source_type"] == "attachment"
    assert r["is_ocr"] is False


@pytest.mark.fts
def test_ocr_header_boilerplate_is_not_indexed(project, tmp_path, monkeypatch):
    # The generated unverified-OCR header must not make every OCR'd image a hit for words
    # like "verified", "image" or "Maschinell"; only the recognised text is searchable.
    _enable_ocr(monkeypatch, txts=("Lieferschein Nummer 4711",), scores=(0.96,))
    note = add_note(project["id"], "Screenshot", "body")
    img = tmp_path / "shot.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    attach_file(note["id"], str(img), home_override=_HOME)

    for boilerplate in ("verified", "RapidOCR", "recognition errors", "Maschinell", "ungeprüft"):
        assert search_notes(boilerplate) == [], boilerplate
    assert len(search_notes("Lieferschein")) == 1


def test_like_fallback_sets_is_ocr_false(project, monkeypatch):
    # Force the LIKE path regardless of this SQLite build.
    monkeypatch.setattr("tools.search.index_available", lambda: False)
    add_note(project["id"], "Budget", "Numbers look good.")

    results = search_notes("Budget")

    assert len(results) == 1
    assert results[0]["is_ocr"] is False


def test_note_hits_carry_is_ocr_false(project):
    # Both the FTS and the LIKE path must always set is_ocr, so skills never KeyError.
    add_note(project["id"], "Budget", "Numbers look good.")

    results = search_notes("Budget")

    assert len(results) == 1
    assert results[0]["is_ocr"] is False
