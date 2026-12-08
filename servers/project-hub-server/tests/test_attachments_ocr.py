"""OCR for image attachments with RapidOCR, opt-in (project-hub#167).

The real `rapidocr` backend is a ~214 MB optional dependency and is never installed in CI,
so every test here injects a fake engine (or simulates its absence). The fake mirrors the
RapidOCR call contract used by the code: it is called as
``engine(path, use_det=True, use_cls=False, use_rec=True)`` and returns an object carrying
``.txts`` (tuple of strings) and ``.scores`` (tuple of floats), or ``.txts = None`` when the
image holds no text.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pytest
from tools import attachments as attachments_module
from tools.attachments import (
    _convert_to_markdown_sibling,
    _extract_ocr_text,
    _is_cjk_only,
    attach_file,
    list_attachments,
    reextract_attachments,
    remove_attachment,
)
from tools.notes import add_note
from tools.projects import create_project

_HOME = Path(tempfile.gettempdir()).resolve()


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr("tools.projects.get_docs_root", lambda: tmp_path)
    return create_project("OCR Project")


@pytest.fixture
def note(project):
    return add_note(project["id"], "Test Note", "Content here")


class _FakeResult:
    def __init__(self, txts, scores):
        self.txts = txts
        self.scores = scores


class _FakeEngine:
    """Records how it was called so a test can assert `use_cls=False` was passed."""

    def __init__(self, txts, scores):
        self._txts = txts
        self._scores = scores
        self.calls: list[dict] = []

    def __call__(self, img, *, use_det=True, use_cls=True, use_rec=True):
        self.calls.append({"img": img, "use_det": use_det, "use_cls": use_cls, "use_rec": use_rec})
        return _FakeResult(self._txts, self._scores)


def _enable_ocr(monkeypatch, engine) -> None:
    """Turn the feature on and pin a fake engine, so no real rapidocr is ever loaded."""
    monkeypatch.setattr(attachments_module, "is_ocr_enabled", lambda: True)
    monkeypatch.setattr(attachments_module, "_ocr_engine", engine)
    monkeypatch.setattr(attachments_module, "_ocr_load_attempted", True)


def _png(dir_: Path, name: str = "screenshot.png") -> Path:
    f = dir_ / name
    f.write_bytes(b"\x89PNG\r\n\x1a\nnot a real png")
    return f


# --- the pure helpers -------------------------------------------------------

def test_is_cjk_only_drops_pure_cjk_line():
    assert _is_cjk_only("图品台") is True


def test_is_cjk_only_keeps_latin_and_mixed():
    assert _is_cjk_only("Rechnung") is False
    assert _is_cjk_only("Kündigung") is False      # German umlaut counts as latin content
    assert _is_cjk_only("图品台G") is False          # a latin glyph present -> not CJK-only
    assert _is_cjk_only("6,90 €") is False          # digits/currency, no CJK


def test_is_cjk_only_drops_empty():
    assert _is_cjk_only("   ") is True


def test_extract_ocr_text_filters_cjk_and_low_score():
    result = _FakeResult(
        txts=("Gültiger Text", "图品台", "×", "6,90 €"),
        scores=(0.95, 0.91, 0.50, 0.88),
    )
    text = _extract_ocr_text(result)
    lines = text.splitlines()
    assert lines == ["Gültiger Text", "6,90 €"]


def test_extract_ocr_text_none_when_no_text():
    assert _extract_ocr_text(_FakeResult(txts=None, scores=None)) == ""
    assert _extract_ocr_text(None) == ""


def test_extract_ocr_text_drops_lines_without_a_score():
    # A scores tuple shorter than txts: lines without a known confidence are dropped,
    # never kept and never an IndexError.
    result = _FakeResult(txts=("Erste Zeile", "ohne Score", "auch ohne"), scores=(0.95,))
    assert _extract_ocr_text(result) == "Erste Zeile"


def test_extract_ocr_text_skips_non_string_lines():
    result = _FakeResult(txts=(None, 42, "Rechnung"), scores=(0.95, 0.95, 0.95))
    assert _extract_ocr_text(result) == "Rechnung"


def test_is_cjk_only_counts_umlaut_letters_as_latin():
    # A line with CJK and only non-ASCII Latin letters (umlauts) is real content.
    assert _is_cjk_only("图ü") is False
    assert _is_cjk_only("图ß") is False


# --- opt-in gating ----------------------------------------------------------

def test_image_stays_image_when_ocr_disabled(project, note, tmp_path, monkeypatch):
    # Default: OCR off. The engine must never even be consulted.
    def _boom():
        pytest.fail("_get_ocr_engine must not be called when OCR is disabled")

    monkeypatch.setattr(attachments_module, "is_ocr_enabled", lambda: False)
    monkeypatch.setattr(attachments_module, "_get_ocr_engine", _boom)

    img = _png(tmp_path)
    result = attach_file(note["id"], str(img), home_override=_HOME)

    assert result["text_status"] == "image"
    assert result["text_path"] is None
    assert not Path(result["path"]).with_name("screenshot.png.ocr.md").exists()


# --- OCR on -----------------------------------------------------------------

def test_image_ocr_creates_sibling_when_enabled(project, note, tmp_path, monkeypatch):
    engine = _FakeEngine(txts=("Rechnung 2026", "Betrag 6,90 €"), scores=(0.96, 0.97))
    _enable_ocr(monkeypatch, engine)

    img = _png(tmp_path)
    result = attach_file(note["id"], str(img), home_override=_HOME)

    assert result["text_status"] == "ocr"
    assert result["text_path"].endswith("screenshot.png.ocr.md")
    sibling = Path(result["text_path"])
    assert sibling.exists()
    body = sibling.read_text(encoding="utf-8")
    assert "Rechnung 2026" in body
    assert "Betrag 6,90 €" in body
    # Marked as machine-generated / unverified.
    assert "OCR" in body
    # The orientation classifier must be off (screenshots are upright).
    assert engine.calls and engine.calls[0]["use_cls"] is False


def test_ocr_empty_image_has_no_sibling(project, note, tmp_path, monkeypatch):
    engine = _FakeEngine(txts=None, scores=None)
    _enable_ocr(monkeypatch, engine)

    img = _png(tmp_path)
    result = attach_file(note["id"], str(img), home_override=_HOME)

    assert result["text_status"] == "empty"
    assert result["text_path"] is None
    assert not Path(result["path"]).with_name("screenshot.png.ocr.md").exists()


def test_svg_and_heic_stay_image_even_with_ocr(project, note, tmp_path, monkeypatch):
    engine = _FakeEngine(txts=("should never run",), scores=(0.99,))
    _enable_ocr(monkeypatch, engine)

    for name in ("drawing.svg", "photo.heic"):
        f = tmp_path / name
        f.write_bytes(b"irrelevant bytes")
        result = attach_file(note["id"], str(f), home_override=_HOME)
        assert result["text_status"] == "image"
        assert result["text_path"] is None
    assert engine.calls == []  # vector/HEIC are never sent to OCR


# --- degrade safely ---------------------------------------------------------

def test_ocr_degrades_to_image_when_engine_unavailable(project, note, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(attachments_module, "is_ocr_enabled", lambda: True)
    monkeypatch.setattr(attachments_module, "_get_ocr_engine", lambda: None)

    img = _png(tmp_path)
    result = attach_file(note["id"], str(img), home_override=_HOME)

    assert result["text_status"] == "image"
    assert result["text_path"] is None
    assert Path(result["path"]).exists()          # the attachment itself is still saved
    assert list_attachments(note["id"]) == [result]


def test_ocr_degrades_when_engine_raises_at_inference(project, note, tmp_path, monkeypatch, capsys):
    class _BoomEngine:
        def __call__(self, *a, **k):
            raise RuntimeError("simulated onnxruntime inference crash")

    _enable_ocr(monkeypatch, _BoomEngine())

    img = _png(tmp_path)
    result = attach_file(note["id"], str(img), home_override=_HOME)

    assert result["text_status"] == "image"
    assert result["text_path"] is None
    assert Path(result["path"]).exists()
    assert "WARNING" in capsys.readouterr().err


def test_ocr_degrades_when_result_parsing_raises(project, note, tmp_path, monkeypatch, capsys):
    # A result whose parsing raises must degrade to `image`, never fail the attach.
    class _BadResult:
        @property
        def txts(self):
            raise RuntimeError("simulated malformed RapidOCR result")

    class _BadEngine:
        def __call__(self, *a, **k):
            return _BadResult()

    _enable_ocr(monkeypatch, _BadEngine())

    img = _png(tmp_path)
    result = attach_file(note["id"], str(img), home_override=_HOME)

    assert result["text_status"] == "image"
    assert result["text_path"] is None
    assert Path(result["path"]).exists()
    assert "WARNING" in capsys.readouterr().err


def test_get_ocr_engine_returns_none_when_rapidocr_not_importable(monkeypatch):
    # The explicit acceptance test: rapidocr missing/broken must yield None, not raise.
    monkeypatch.setattr(attachments_module, "_ocr_engine", None)
    monkeypatch.setattr(attachments_module, "_ocr_load_attempted", False)

    class _BrokenRapidOCR:
        def __init__(self, *a, **k):
            raise OSError("simulated broken rapidocr/onnxruntime native lib")

    fake_module = type(sys)("rapidocr")
    fake_module.RapidOCR = _BrokenRapidOCR
    monkeypatch.setitem(sys.modules, "rapidocr", fake_module)

    assert attachments_module._get_ocr_engine() is None


# --- sibling collision safety ----------------------------------------------

def test_ocr_sibling_never_overwrites_existing_file(tmp_path, monkeypatch):
    engine = _FakeEngine(txts=("text",), scores=(0.99,))
    _enable_ocr(monkeypatch, engine)

    dest_dir = tmp_path / "attachments"
    dest_dir.mkdir()
    dest = dest_dir / "screenshot.png"
    dest.write_bytes(b"\x89PNG\r\n\x1a\n")
    occupied = dest.with_name("screenshot.png.ocr.md")
    occupied.write_text("a real attachment literally named screenshot.png.ocr.md")

    status, text_path = _convert_to_markdown_sibling(dest)

    assert status == "failed"
    assert text_path is None
    assert occupied.read_text() == "a real attachment literally named screenshot.png.ocr.md"


# --- remove_attachment deletes the .ocr.md sibling --------------------------

def test_remove_attachment_deletes_ocr_sibling(project, note, tmp_path, monkeypatch):
    engine = _FakeEngine(txts=("some ocr text",), scores=(0.95,))
    _enable_ocr(monkeypatch, engine)

    img = _png(tmp_path)
    result = attach_file(note["id"], str(img), home_override=_HOME)
    stored_file = Path(result["path"])
    sibling = Path(result["text_path"])
    assert sibling.exists()

    remove_attachment(note["id"], result["name"], confirm=True)

    assert not stored_file.exists()
    assert not sibling.exists()


# --- reextract processes images once OCR is enabled -------------------------

def test_reextract_ocrs_image_when_enabled(project, note, tmp_path, monkeypatch):
    # Attach with OCR off -> status image.
    monkeypatch.setattr(attachments_module, "is_ocr_enabled", lambda: False)
    img = _png(tmp_path)
    result = attach_file(note["id"], str(img), home_override=_HOME)
    assert result["text_status"] == "image"

    # Now enable OCR and re-extract -> the image gains OCR text.
    engine = _FakeEngine(txts=("recovered text",), scores=(0.95,))
    _enable_ocr(monkeypatch, engine)

    report = reextract_attachments(dry_run=False, project_id=project["id"])

    assert any(r["name"] == result["name"] and r["text_status"] == "ocr"
               for r in report["regenerated"])
    stored = list_attachments(note["id"])[0]
    assert stored["text_status"] == "ocr"
    assert stored["text_path"].endswith("screenshot.png.ocr.md")
    assert Path(stored["text_path"]).exists()


def test_reextract_never_deletes_foreign_file_in_ocr_slot_of_image(project, note, tmp_path, monkeypatch):
    # An `image` entry never had a plugin-generated .ocr.md, so a file sitting in that slot
    # belongs to someone else: reextract must skip the entry and leave the file untouched.
    monkeypatch.setattr(attachments_module, "is_ocr_enabled", lambda: False)
    img = _png(tmp_path)
    result = attach_file(note["id"], str(img), home_override=_HOME)
    foreign = Path(result["path"]).with_name("screenshot.png.ocr.md")
    foreign.write_text("IMPORTANT USER DATA", encoding="utf-8")

    engine = _FakeEngine(txts=("ocr output",), scores=(0.95,))
    _enable_ocr(monkeypatch, engine)

    report = reextract_attachments(dry_run=False, project_id=project["id"])

    assert foreign.read_text(encoding="utf-8") == "IMPORTANT USER DATA"
    assert any(r["name"] == "screenshot.png" for r in report["skipped"])
    assert not any(r["name"] == "screenshot.png" for r in report["regenerated"])
    assert list_attachments(note["id"])[0]["text_status"] == "image"
    assert engine.calls == []


def test_reextract_never_deletes_foreign_file_in_ocr_slot_of_legacy_entry(
    project, note, tmp_path, monkeypatch
):
    # A legacy entry (no text_status) predates OCR, so its .ocr.md slot was never generated
    # by the plugin either.
    import json

    from tools.db import db_connection

    monkeypatch.setattr(attachments_module, "is_ocr_enabled", lambda: False)
    img = _png(tmp_path)
    result = attach_file(note["id"], str(img), home_override=_HOME)
    legacy = [{"name": result["name"], "path": result["path"], "size": result["size"]}]
    with db_connection() as conn:
        with conn:
            conn.execute(
                "UPDATE notes SET attachments = ? WHERE id = ?", (json.dumps(legacy), note["id"])
            )
    foreign = Path(result["path"]).with_name("screenshot.png.ocr.md")
    foreign.write_text("IMPORTANT USER DATA", encoding="utf-8")

    _enable_ocr(monkeypatch, _FakeEngine(txts=("ocr output",), scores=(0.95,)))

    report = reextract_attachments(dry_run=False, project_id=project["id"])

    assert foreign.read_text(encoding="utf-8") == "IMPORTANT USER DATA"
    assert any(r["name"] == "screenshot.png" for r in report["skipped"])


def test_reextract_regenerates_md_sibling_of_file_named_dot_ocr(project, note, tmp_path, monkeypatch):
    # A file literally named "foo.ocr" is no image: its slot is the ordinary "foo.ocr.md",
    # which reextract regenerates — the name only looks like an OCR slot.
    import json

    from tools.db import db_connection

    att_dir = Path(project["docs_path"]) / "attachments"
    att_dir.mkdir(parents=True, exist_ok=True)
    original = att_dir / "foo.ocr"
    original.write_text("plain text content", encoding="utf-8")
    stale = att_dir / "foo.ocr.md"
    stale.write_text("stale generated sibling", encoding="utf-8")
    legacy = [{"name": "foo.ocr", "path": str(original), "size": original.stat().st_size}]
    with db_connection() as conn:
        with conn:
            conn.execute(
                "UPDATE notes SET attachments = ? WHERE id = ?", (json.dumps(legacy), note["id"])
            )

    _enable_ocr(monkeypatch, _FakeEngine(txts=("never used",), scores=(0.95,)))

    report = reextract_attachments(dry_run=False, project_id=project["id"])

    assert not any(r["name"] == "foo.ocr" for r in report["skipped"])
    assert any(r["name"] == "foo.ocr" for r in report["regenerated"])


def test_reextract_dry_run_does_not_touch_image(project, note, tmp_path, monkeypatch):
    monkeypatch.setattr(attachments_module, "is_ocr_enabled", lambda: False)
    img = _png(tmp_path)
    result = attach_file(note["id"], str(img), home_override=_HOME)

    engine = _FakeEngine(txts=("recovered text",), scores=(0.95,))
    _enable_ocr(monkeypatch, engine)

    report = reextract_attachments(dry_run=True, project_id=project["id"])

    assert any(r["name"] == result["name"] and r["text_status"] is None
               for r in report["regenerated"])
    # Nothing written on a dry run.
    assert list_attachments(note["id"])[0]["text_status"] == "image"
    assert not Path(result["path"]).with_name("screenshot.png.ocr.md").exists()
    assert engine.calls == []
