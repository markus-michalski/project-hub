"""Readable-text extraction from `.eml` files, standard library only.

MarkItDown renders a `.eml` as a raw MIME dump: transport headers, quoted-printable
bodies (unreadable umlauts) and base64 attachment blobs — effectively unsearchable
and context-flooding (project-hub#148). This module parses the mail with the stdlib
`email` package (`policy.default`, no new dependency) and emits clean text:

- a labelled header block (From, To, Cc, Date, Subject),
- the decoded body (prefers text/plain, else text/html converted to text),
- one labelled section per real attachment whose text could be extracted, each
  capped with a visible truncation marker; inline images / signature logos skipped.

If the input does not parse as a recognizable mail, `extract_eml_text` raises
`EmlParseError` — the caller writes no sibling and records a `failed` status rather
than falling back to the raw dump (a wrong-looking-fine sibling is worse than none).
"""
from __future__ import annotations

import email
from email.message import EmailMessage
from email.policy import default as _default_policy
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Optional

# Per-attachment extracted-text cap (characters), with a visible truncation marker.
_ATTACHMENT_TEXT_CAP = 20_000
_TRUNCATION_MARKER = "\n\n[... gekürzt / truncated ...]"

_HEADER_FIELDS = ("From", "To", "Cc", "Date", "Subject")

# Callback that turns an inner attachment's raw bytes + filename into extracted
# text, or None when it cannot be read. Injected by the caller so this module
# stays free of the heavy MarkItDown import chain.
ConvertBytes = Callable[[bytes, str], Optional[str]]


class EmlParseError(Exception):
    """Raised when a `.eml` file has no recognizable mail structure."""


class _HTMLTextExtractor(HTMLParser):
    """Minimal HTML-to-text: keeps visible text, drops script/style, turns block
    tags into line breaks. Good enough to make an HTML mail body readable without
    pulling in a parser dependency."""

    _BLOCK_TAGS = {"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6"}
    _DROP_TAGS = {"script", "style", "head", "title"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._drop_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._DROP_TAGS:
            self._drop_depth += 1
        elif tag in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._DROP_TAGS and self._drop_depth:
            self._drop_depth -= 1
        elif tag in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._drop_depth:
            self._parts.append(data)

    def get_text(self) -> str:
        lines = [line.strip() for line in "".join(self._parts).splitlines()]
        text = "\n".join(lines)
        while "\n\n\n" in text:
            text = text.replace("\n\n\n", "\n\n")
        return text.strip()


def _html_to_text(html: str) -> str:
    parser = _HTMLTextExtractor()
    parser.feed(html)
    parser.close()
    return parser.get_text()


def _body_text(msg: EmailMessage) -> str:
    body = msg.get_body(preferencelist=("plain", "html"))
    if body is None:
        return ""
    content = body.get_content()
    if not isinstance(content, str):
        return ""
    if body.get_content_type() == "text/html":
        return _html_to_text(content)
    return content.strip()


def _attachment_sections(msg: EmailMessage, convert_attachment: Optional[ConvertBytes]) -> list[str]:
    sections: list[str] = []
    for att in msg.iter_attachments():
        if att.get_content_maintype() == "image":
            # Inline logos / image attachments: skipped like the outer image policy
            # (Claude reads images natively; no real OCR here — see #147).
            continue
        filename = att.get_filename() or "(unbenannt)"
        payload = att.get_content()
        if isinstance(payload, str):
            text: Optional[str] = payload.strip()
        elif isinstance(payload, (bytes, bytearray)) and convert_attachment is not None:
            text = convert_attachment(bytes(payload), filename)
        else:
            text = None
        if not text:
            continue
        if len(text) > _ATTACHMENT_TEXT_CAP:
            text = text[:_ATTACHMENT_TEXT_CAP] + _TRUNCATION_MARKER
        sections.append(f"## Anhang: {filename} ({att.get_content_type()})\n\n{text}")
    return sections


def extract_eml_text(path: Path, convert_attachment: Optional[ConvertBytes] = None) -> str:
    """Parse the `.eml` at `path` and return clean, readable text.

    `convert_attachment` extracts text from an inner attachment's bytes (e.g. via
    MarkItDown); when None, only text/* inner attachments contribute a section.

    Raises `EmlParseError` if the file has neither any of the standard headers
    (From/To/Cc/Date/Subject) nor an extractable attachment — i.e. it does not look
    like a real mail (corrupt input), so the caller can record `failed` instead of
    emitting garbage.
    """
    with path.open("rb") as fh:
        msg = email.message_from_binary_file(fh, policy=_default_policy)

    header_lines = [f"- **{field}:** {msg[field]}" for field in _HEADER_FIELDS if msg[field]]
    body = _body_text(msg)
    sections = _attachment_sections(msg, convert_attachment)

    if not header_lines and not sections:
        raise EmlParseError(f"{path.name}: no recognizable mail headers or attachments")

    out: list[str] = ["# E-Mail", "", "## Kopf"]
    out.extend(header_lines or ["- (keine Kopfzeilen)"])
    out.extend(["", "## Nachricht", body or "(kein Textinhalt)"])
    for section in sections:
        out.extend(["", section])
    return "\n".join(out).strip() + "\n"
