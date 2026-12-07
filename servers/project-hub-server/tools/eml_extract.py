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
from email.message import EmailMessage, MIMEPart
from email.policy import default as _default_policy
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Optional

# Size caps (characters) keep a single mail from flooding the context: the decoded
# body, each extracted attachment section, and the number of sections. Each cut is
# made visible with a truncation marker.
_BODY_TEXT_CAP = 50_000
_ATTACHMENT_TEXT_CAP = 20_000
_MAX_ATTACHMENT_SECTIONS = 20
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


def _cap(text: str, limit: int) -> str:
    if len(text) > limit:
        return text[:limit] + _TRUNCATION_MARKER
    return text


def _part_content(part: MIMEPart) -> object:
    """`part.get_content()`, degrading instead of raising on a bad charset.

    A declared charset that is no registered codec (e.g. the real-world label
    "unknown-8bit", or a typo) makes get_content() raise LookupError. One such part
    must not cost the whole mail its header block and the other sections, so the
    raw transfer-decoded bytes are decoded as UTF-8 with replacement characters.
    """
    try:
        return part.get_content()
    except (LookupError, UnicodeError):
        raw = part.get_payload(decode=True)
        if isinstance(raw, (bytes, bytearray)):
            return bytes(raw).decode("utf-8", errors="replace")
        return None


def _body_text(msg: EmailMessage) -> str:
    body = msg.get_body(preferencelist=("plain", "html"))
    if body is None:
        return ""
    content = _part_content(body)
    if not isinstance(content, str):
        return ""
    if body.get_content_type() == "text/html":
        return _html_to_text(content)
    return content.strip()


def _header_lines(msg: EmailMessage) -> list[str]:
    return [f"- **{field}:** {msg[field]}" for field in _HEADER_FIELDS if msg[field]]


def _render_forwarded(inner: EmailMessage) -> str:
    """Header block and body of a forwarded mail (a message/rfc822 attachment)."""
    lines = _header_lines(inner)
    body = _body_text(inner)
    return "\n".join(lines + ([""] if lines and body else []) + ([body] if body else [])).strip()


def _attachment_sections(msg: EmailMessage, convert_attachment: Optional[ConvertBytes]) -> list[str]:
    sections: list[str] = []
    skipped = 0
    for att in msg.iter_attachments():
        if att.get_content_maintype() == "image":
            # Inline logos / image attachments: skipped like the outer image policy
            # (Claude reads images natively; no real OCR here — see #147).
            continue
        if len(sections) >= _MAX_ATTACHMENT_SECTIONS:
            # Count the overflow without decoding or converting it: extraction
            # (temp file + MarkItDown) is the expensive part of a large mail.
            skipped += 1
            continue
        filename = att.get_filename() or "(unbenannt)"
        payload = _part_content(att)
        if isinstance(payload, EmailMessage):
            text: Optional[str] = _render_forwarded(payload)
        elif isinstance(payload, str):
            text = payload.strip()
        elif isinstance(payload, (bytes, bytearray)) and convert_attachment is not None:
            text = convert_attachment(bytes(payload), filename)
        else:
            text = None
        if not text:
            continue
        text = _cap(text, _ATTACHMENT_TEXT_CAP)
        sections.append(f"## Anhang: {filename} ({att.get_content_type()})\n\n{text}")
    if skipped:
        sections.append(f"[... {skipped} weitere Anhänge ausgelassen / attachments omitted ...]")
    return sections


def extract_eml_text(path: Path, convert_attachment: Optional[ConvertBytes] = None) -> str:
    """Parse the `.eml` at `path` and return clean, readable text.

    `convert_attachment` extracts text from an inner attachment's bytes (e.g. via
    MarkItDown); when None, only text/* inner attachments contribute a section.

    Raises `EmlParseError` when the input does not look like a mail at all, so the
    caller can record `failed` instead of emitting garbage: no extractable attachment
    and either no header of any kind (corrupt bytes parse as one headerless body) or
    neither a standard header (From/To/Cc/Date/Subject) nor a readable body. A
    fragment with only non-standard headers but a readable body is accepted.
    """
    with path.open("rb") as fh:
        msg = email.message_from_binary_file(fh, policy=_default_policy)

    header_lines = _header_lines(msg)
    body = _body_text(msg)
    sections = _attachment_sections(msg, convert_attachment)

    has_any_header = bool(msg.keys())
    looks_like_mail = bool(sections) or (has_any_header and bool(header_lines or body))
    if not looks_like_mail:
        raise EmlParseError(f"{path.name}: no recognizable mail headers, body or attachments")

    out: list[str] = ["# E-Mail", "", "## Kopf"]
    out.extend(header_lines or ["- (keine Kopfzeilen)"])
    out.extend(["", "## Nachricht", _cap(body, _BODY_TEXT_CAP) if body else "(kein Textinhalt)"])
    for section in sections:
        out.extend(["", section])
    return "\n".join(out).strip() + "\n"
