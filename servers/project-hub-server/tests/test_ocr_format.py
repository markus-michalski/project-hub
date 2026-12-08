"""The OCR sibling format shared by attachments.py and search_index.py (project-hub#167)."""
from tools.ocr_format import render_ocr_sibling, strip_ocr_header


def test_rendered_sibling_marks_text_as_unverified_ocr():
    content = render_ocr_sibling("shot.png", "Zeile eins\nZeile zwei")
    assert "OCR" in content
    assert "NOT verified" in content
    assert "shot.png" in content
    assert content.endswith("Zeile eins\nZeile zwei\n")


def test_strip_header_returns_only_recognised_text():
    content = render_ocr_sibling("shot.png", "Zeile eins\nZeile zwei")
    assert strip_ocr_header(content) == "Zeile eins\nZeile zwei\n"


def test_strip_header_keeps_text_when_blank_line_was_removed():
    # A hand-edited sibling that kept the header but lost the blank line still keeps its
    # recognised text in the index.
    content = render_ocr_sibling("shot.png", "Zeile eins").replace("\n\n", "\n")
    assert strip_ocr_header(content) == "Zeile eins\n"


def test_strip_header_leaves_hand_edited_content_unchanged():
    content = "# Eigene Notizen\n\nvom Nutzer geschrieben"
    assert strip_ocr_header(content) == content
