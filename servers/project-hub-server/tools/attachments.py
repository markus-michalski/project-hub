"""File attachment operations for notes.

Every file copy also generates a best-effort `<name>.md` sibling (via MarkItDown)
so the text content of PDFs/DOCX/XLSX etc. is available without re-parsing the
binary on every read. Images are skipped (no real OCR); `.eml` mails are parsed into
clean text by the stdlib path (tools/eml_extract.py) instead of MarkItDown's raw MIME
dump. Each attachment records a reading status and content hash (project-hub#149).
See _convert_to_markdown_sibling().
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional

from .db import db_connection
from .eml_extract import EmlParseError, extract_eml_text
from .notes import get_note, paths_referenced_by_other_notes
from .overview import regenerate_overview
from .projects import get_project_by_id
from .search_index import sync_note as sync_note_to_index

_SIZE_WARN_BYTES = 10 * 1024 * 1024  # 10 MB
_HASH_CHUNK_BYTES = 64 * 1024

# MarkItDown only extracts EXIF metadata for images (no llm_client wired in),
# not real OCR text — a sibling .md would just be metadata noise. Claude reads
# images natively, so skipping them is strictly better. Recorded as text_status
# "image" (see _convert_to_markdown_sibling / project-hub#149).
_IMAGE_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp",
    ".tiff", ".tif", ".svg", ".heic",
}

# Files that are already readable Markdown/text: no extraction needed and no
# sibling written — the copied file itself is the text (text_status "extracted").
_ALREADY_TEXT_EXTENSIONS = {".md", ".markdown"}

# Lazily instantiated on first real use — importing markitdown pulls in a heavy
# transitive chain (pandas, numpy, onnxruntime, ~215 MB) that would otherwise
# slow down every MCP server cold start, even sessions that never touch attachments.
# Typed as Any (not markitdown.MarkItDown) so mypy never has to resolve markitdown's
# own type stubs, which transitively pull in a numpy stub requiring Python 3.12+
# syntax — incompatible with this project's `python_version = "3.11"` mypy target.
_markitdown: Optional[Any] = None
_markitdown_load_attempted = False


def _get_markitdown() -> Optional[Any]:
    global _markitdown, _markitdown_load_attempted
    if _markitdown is not None or _markitdown_load_attempted:
        return _markitdown
    _markitdown_load_attempted = True
    try:
        from markitdown import MarkItDown

        _markitdown = MarkItDown()
    except Exception as exc:
        # Markdown-sibling generation is best-effort — a missing markitdown
        # install, or a broken native dependency (e.g. onnxruntime failing to
        # load its platform binary), must not disable attach_file/remove_attachment.
        print(f"[project-hub] WARNING: markitdown unavailable: {exc}", file=sys.stderr)
        _markitdown = None
    return _markitdown


def _sha256_file(path: Path) -> str:
    """Streaming SHA-256 of a file's bytes — never loads the whole file at once."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(_HASH_CHUNK_BYTES), b""):
            h.update(chunk)
    return h.hexdigest()


def _has_non_whitespace(path: Path) -> bool:
    """True once any non-whitespace byte is found; reads in bounded chunks and stops
    early, so a large text file is never loaded whole just to test for emptiness."""
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(_HASH_CHUNK_BYTES), b""):
            if chunk.strip():
                return True
    return False


def _is_unsupported_format_error(exc: Exception) -> bool:
    """True if `exc` is MarkItDown's UnsupportedFormatException (no converter
    accepts the file), as opposed to FileConversionException or any other error.

    Matched by class name across the MRO so we neither import markitdown eagerly
    (importing it pulls in the ~215 MB pandas/numpy/onnxruntime chain — the whole
    point of the lazy _get_markitdown) nor depend on markitdown's module layout.
    """
    return any(cls.__name__ == "UnsupportedFormatException" for cls in type(exc).__mro__)


def _convert_to_markdown_sibling(dest: Path) -> tuple[str, Optional[str]]:
    """Best-effort: write `dest.name + '.md'` next to a copied attachment and
    classify what happened. Returns `(text_status, text_path)`:

    - ``"image"``      — an image, skipped by design; ``text_path`` is None.
    - ``"extracted"``  — readable text is available at ``text_path`` (the generated
                         ``<name>.md`` sibling, or for a file that is already Markdown
                         the copied file itself).
    - ``"empty"``      — conversion produced only whitespace; no sibling written.
    - ``"unsupported"``— no MarkItDown converter accepts this format.
    - ``"failed"``     — conversion raised, the backend was unavailable, or the
                         sibling path was already occupied by an unrelated file.

    Never raises — conversion failures only warn to stderr and must never abort
    the attachment copy itself. Never overwrites an existing file at the sibling
    path either: that path could already be occupied by an unrelated attachment
    (e.g. a real file literally named "notes.md"), so a collision just means no
    sibling gets written this time, rather than silently destroying user data.
    """
    suffix = dest.suffix.lower()
    if suffix in _IMAGE_EXTENSIONS:
        return "image", None
    if suffix in _ALREADY_TEXT_EXTENSIONS:
        # Already readable text — the copied file itself is the text, nothing to
        # extract and no sibling to write (which would also be a pointless `.md.md`).
        # A whitespace-only file reports `empty`, like any other format without text.
        try:
            has_text = _has_non_whitespace(dest)
        except OSError:
            return "failed", None
        return ("extracted", str(dest)) if has_text else ("empty", None)
    if suffix == ".eml":
        # MarkItDown turns .eml into a raw MIME dump; use the stdlib parser instead
        # (project-hub#148). A parse failure yields `failed`, never a raw-dump sibling.
        return _convert_eml_sibling(dest)
    sibling = dest.with_name(dest.name + ".md")
    if sibling.exists():
        return "failed", None
    markitdown = _get_markitdown()
    if markitdown is None:
        return "failed", None
    try:
        result = markitdown.convert(str(dest))
        markdown = result.markdown.strip()
    except Exception as exc:
        if _is_unsupported_format_error(exc):
            return "unsupported", None
        print(
            f"[project-hub] WARNING: Markdown conversion failed for {dest.name}: {exc}",
            file=sys.stderr,
        )
        return "failed", None
    if not markdown:
        return "empty", None
    try:
        sibling.write_text(markdown, encoding="utf-8")
    except OSError as exc:
        print(
            f"[project-hub] WARNING: Could not write Markdown sibling for {dest.name}: {exc}",
            file=sys.stderr,
        )
        return "failed", None
    return "extracted", str(sibling)


def _extract_bytes_via_markitdown(payload: bytes, filename: str) -> Optional[str]:
    """Extract text from an inner mail attachment's raw bytes via MarkItDown.

    MarkItDown works on paths, so the bytes are written to a short-lived temp file
    carrying the attachment's own suffix (so the right converter is chosen) and
    removed again. Returns the extracted text, or None when nothing could be read.
    """
    markitdown = _get_markitdown()
    if markitdown is None:
        return None
    suffix = Path(filename).suffix or ".bin"
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            # Record the path before writing: with delete=False the file already
            # exists, so a failing write must still be cleaned up in `finally`.
            tmp_path = Path(tmp.name)
            tmp.write(payload)
        result = markitdown.convert(str(tmp_path))
        return result.markdown.strip() or None
    except Exception as exc:
        print(
            f"[project-hub] WARNING: inner .eml attachment {filename} not extracted: {exc}",
            file=sys.stderr,
        )
        return None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _convert_eml_sibling(dest: Path) -> tuple[str, Optional[str]]:
    """Write a clean-text sibling for a `.eml` attachment (project-hub#148).

    Returns `(text_status, text_path)` with the same vocabulary as
    `_convert_to_markdown_sibling`. Never overwrites an existing sibling, and on a
    parse failure returns `failed` without writing anything — no raw-dump fallback.
    """
    sibling = dest.with_name(dest.name + ".md")
    if sibling.exists():
        return "failed", None
    try:
        text = extract_eml_text(dest, convert_attachment=_extract_bytes_via_markitdown).strip()
    except EmlParseError as exc:
        print(f"[project-hub] WARNING: .eml parse failed for {dest.name}: {exc}", file=sys.stderr)
        return "failed", None
    except Exception as exc:
        print(f"[project-hub] WARNING: .eml extraction failed for {dest.name}: {exc}", file=sys.stderr)
        return "failed", None
    if not text:
        return "empty", None
    try:
        sibling.write_text(text, encoding="utf-8")
    except OSError as exc:
        print(
            f"[project-hub] WARNING: Could not write .eml sibling for {dest.name}: {exc}",
            file=sys.stderr,
        )
        return "failed", None
    return "extracted", str(sibling)


def _get_attachments_dir(note: dict) -> Path:
    project = get_project_by_id(note["project_id"])
    if not project or not project.get("docs_path"):
        raise ValueError(f"Project for note {note['id']} has no docs_path")
    return Path(project["docs_path"]) / "attachments"


def _resolve_source(file_path: str, home: Path) -> Path:
    """Resolve `file_path` and confirm it exists, is a regular file, lives under
    `home`, and isn't hidden.

    Shared validation for attach_file() and attach_files(). The existence/traversal
    checks are unchanged from attach_file()'s pre-extraction behavior. Two checks
    were added when attach_files() made batch/folder-shaped imports mandatory
    (project-hub#134 review):
    - is_file(): exists() is also true for directories and FIFOs — a directory makes
      shutil.copy2() raise immediately, but a FIFO makes it block forever waiting for
      a writer. Reject anything that isn't a regular file up front.
    - hidden-path guard: with preservation now mandatory and often folder-shaped,
      silently sweeping up a dotfile like ~/.ssh/id_rsa or ~/.aws/credentials is a
      real risk a single "under $HOME" boundary doesn't cover. Any dotfile path
      component between `home` and the file is refused.
    """
    source = Path(file_path).resolve()
    if not source.exists():
        raise FileNotFoundError(f"File not found: {file_path}")
    try:
        rel = source.relative_to(home)
    except ValueError:
        raise ValueError(f"Path traversal blocked: {file_path} is not under {home}") from None
    if not source.is_file():
        raise ValueError(f"Not a regular file: {file_path}")
    if any(part.startswith(".") for part in rel.parts):
        raise ValueError(f"Refusing to attach a hidden/dotfile path: {file_path}")
    return source


def _copy_with_disambiguation(
    source: Path, dest_dir: Path, dest_name: str
) -> tuple[Path, str, Optional[str]]:
    """Copy `source` into `dest_dir` as `dest_name`, never silently overwriting an
    existing file that happens to share that name — disambiguates with a counter
    suffix instead (`invoice-2.pdf`, `invoice-3.pdf`, ...).

    Returns `(dest, text_status, text_path)`: the actual destination path used plus
    the reading status and text location from `_convert_to_markdown_sibling`.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    name_path = Path(dest_name)
    stem, suffix = name_path.stem, name_path.suffix
    dest = dest_dir / dest_name
    counter = 2
    while dest.exists():
        dest = dest_dir / f"{stem}-{counter}{suffix}"
        counter += 1
    shutil.copy2(source, dest)
    text_status, text_path = _convert_to_markdown_sibling(dest)
    return dest, text_status, text_path


def _project_attachment_hashes(project_id: int) -> dict[str, str]:
    """Map sha256 -> stored path for every attachment already in the project.

    Attachments live inside each note's `attachments` JSON column, so this scans
    all notes of the project. Entries written before #149 carry no `sha256` and are
    simply skipped (they match nothing). Used to flag a newly attached file whose
    bytes already exist in the project with a `duplicate_of` hint.

    Cost: one scan of every note's JSON per attach call (once per batch for
    attach_files). Fine at current project sizes; if attach latency ever matters for
    large projects, this is the place for an index on the hash.
    """
    hashes: dict[str, str] = {}
    with db_connection() as conn:
        rows = conn.execute(
            "SELECT attachments FROM notes WHERE project_id = ?", (project_id,)
        ).fetchall()
    for row in rows:
        for att in json.loads(row["attachments"]):
            digest = att.get("sha256")
            if digest and digest not in hashes:
                hashes[digest] = att.get("path")
    return hashes


def attach_file(
    note_id: int,
    file_path: str,
    *,
    home_override: Optional[Path] = None,
) -> dict:
    """Copy a local file to the note's attachments folder and store the reference.

    home_override: used in tests to simulate a different home directory for
    path-traversal checking.
    """
    note = get_note(note_id)
    if note is None:
        raise ValueError(f"Note not found: {note_id}")

    # .resolve() matters on Windows: home_override/Path.home() can be an 8.3
    # short path (e.g. RUNNER~1) that won't compare equal to the resolved
    # long-form `source` below even for genuinely identical directories.
    home = (home_override or Path.home()).resolve()
    source = _resolve_source(file_path, home)

    size = source.stat().st_size
    if size > _SIZE_WARN_BYTES:
        print(
            f"[project-hub] WARNING: Attachment {source.name} is {size / 1024 / 1024:.1f} MB (> 10 MB)",
            file=sys.stderr,
        )

    sha256 = _sha256_file(source)
    # Check for a project-wide duplicate before persisting, so the scan never sees
    # the entry we are about to add.
    duplicate_path = _project_attachment_hashes(note["project_id"]).get(sha256)

    dest_dir = _get_attachments_dir(note)
    dest, text_status, text_path = _copy_with_disambiguation(source, dest_dir, source.name)

    attachment = {
        "name": dest.name,
        "path": str(dest),
        "size": size,
        "sha256": sha256,
        "text_status": text_status,
        "text_path": text_path,
    }

    current = json.loads(note["attachments"])
    current.append(attachment)

    with db_connection() as conn:
        with conn:
            conn.execute(
                "UPDATE notes SET attachments = ? WHERE id = ?",
                (json.dumps(current), note_id),
            )

    if text_status == "extracted":
        sync_note_to_index(note_id)  # index the new attachment's text (#150)

    regenerate_overview(note["project_id"])  # the new attachment shows in the overview (#153)

    # `duplicate_of` is a transient hint, never persisted into the stored entry
    # (#149 scope: only name/path/size/sha256/text_status/text_path are keys).
    result = dict(attachment)
    if duplicate_path is not None:
        result["duplicate_of"] = duplicate_path
    return result


def attach_files(
    note_id: int,
    file_paths: list[str],
    *,
    home_override: Optional[Path] = None,
) -> dict:
    """Copy multiple local files into the note's attachments folder in one call.

    Unlike attach_file(), a bad individual path (missing file, not a regular file,
    hidden/dotfile, path-traversal violation) is collected instead of raised, so
    one bad entry in a batch (e.g. someone pointed Claude at a whole folder) never
    loses the rest — see project-hub#134. Note-level problems still raise ValueError
    immediately, since there is nothing per-file to isolate them from: the note not
    existing, or (via _get_attachments_dir) the project having no docs_path. Callers
    that create a note and attach in the same step (see add_note()'s source_paths)
    must catch this — the note row may already be committed by the time it's raised.

    Returns {"attached": [...], "failed": [{"path", "error"}, ...]}. Each attached entry
    is {"name", "path", "size", "sha256", "text_status", "text_path"}, plus a transient
    "duplicate_of" hint (never persisted) when its bytes already exist in the project
    or earlier in this batch.
    """
    note = get_note(note_id)
    if note is None:
        raise ValueError(f"Note not found: {note_id}")

    home = (home_override or Path.home()).resolve()
    dest_dir = _get_attachments_dir(note)

    attached: list[dict] = []
    failed: list[dict] = []
    seen: set[Path] = set()
    # Seed with the project's existing hashes so a batch file duplicating an
    # already-stored attachment is flagged, not only duplicates within this batch.
    known_hashes = _project_attachment_hashes(note["project_id"])

    for file_path in file_paths:
        try:
            source = _resolve_source(file_path, home)
            if source in seen:
                continue  # same resolved file passed twice in this batch — skip silently
            seen.add(source)
            size = source.stat().st_size
            if size > _SIZE_WARN_BYTES:
                print(
                    f"[project-hub] WARNING: Attachment {source.name} is "
                    f"{size / 1024 / 1024:.1f} MB (> 10 MB)",
                    file=sys.stderr,
                )
            sha256 = _sha256_file(source)
            dest, text_status, text_path = _copy_with_disambiguation(source, dest_dir, source.name)
            entry = {
                "name": dest.name,
                "path": str(dest),
                "size": size,
                "sha256": sha256,
                "text_status": text_status,
                "text_path": text_path,
            }
            result_entry = dict(entry)
            duplicate_path = known_hashes.get(sha256)
            if duplicate_path is not None:
                result_entry["duplicate_of"] = duplicate_path
            else:
                known_hashes[sha256] = str(dest)
            attached.append(result_entry)
        except (ValueError, OSError) as exc:  # FileNotFoundError is an OSError subclass
            failed.append({"path": file_path, "error": str(exc)})

    if attached:
        # Persist the stored shape only — strip the transient `duplicate_of` hint.
        current = json.loads(note["attachments"])
        current.extend({k: v for k, v in a.items() if k != "duplicate_of"} for a in attached)
        with db_connection() as conn:
            with conn:
                conn.execute(
                    "UPDATE notes SET attachments = ? WHERE id = ?",
                    (json.dumps(current), note_id),
                )
        # Re-index the note once for the whole batch; picks up every extracted text (#150).
        sync_note_to_index(note_id)
        regenerate_overview(note["project_id"])  # the batch shows in the overview (#153)

    return {"attached": attached, "failed": failed}


def list_attachments(note_id: int) -> list[dict]:
    """Return all attachments for a note."""
    note = get_note(note_id)
    if note is None:
        raise ValueError(f"Note not found: {note_id}")
    return json.loads(note["attachments"])


def _generated_sibling(entry: dict, file_path: Path) -> Optional[Path]:
    """The text sibling that was generated for `entry`, if any, to delete with it.

    Entries since #149 record it: only an `extracted` entry whose `text_path` is a
    separate file has one. A `failed` entry has none, which matters when its sibling
    path was refused because a different attachment already sits there (e.g. a real
    `notes.md` next to `notes`) — guessing by name would delete that attachment.
    Legacy entries without `text_status` fall back to the `<name>.md` convention.
    """
    if "text_status" not in entry:
        return file_path.with_name(file_path.name + ".md")
    text_path = entry.get("text_path")
    if entry.get("text_status") == "extracted" and text_path and text_path != entry["path"]:
        return Path(text_path)
    return None


def remove_attachment(note_id: int, file_name: str, *, confirm: bool) -> dict:
    """Remove an attachment by file name — permanently deletes the file and its
    generated text sibling (if any) from disk, no dry-run or trash, and updates the DB.

    confirm: MUST be exactly ``True`` — keyword-only, no default, so every caller passes
    it explicitly. Anything else raises ``ValueError`` before the note is even looked up.
    Pass ``True`` only after showing the user the exact attachment name and getting an
    explicit yes (project-hub#126). Attachments are often the only copy of a document:
    project-hub#134 made preserving originals mandatory precisely because the source
    folders get deleted after an import.

    The DB and the search index/overview are updated before the files are deleted: if
    the deletion fails, the result is an orphaned but recoverable file, never a DB entry
    pointing at a document that no longer exists. A file that cannot be deleted raises
    ``OSError`` naming the path(s) left on disk; the note no longer references them.

    A file another note still points at is not deleted, only this note's reference:
    returns ``{"kept_referenced_files": [...]}`` with those paths (empty when every file
    belonged to this note alone).
    """
    if confirm is not True:
        raise ValueError(
            "remove_attachment was called without user confirmation (confirm=True required)"
        )

    note = get_note(note_id)
    if note is None:
        raise ValueError(f"Note not found: {note_id}")

    current: list[dict] = json.loads(note["attachments"])
    match = next((a for a in current if a["name"] == file_name), None)
    if match is None:
        raise ValueError(f"Attachment not found: {file_name}")

    # Legacy notes (before #79) can hold several entries for the same stored file; once
    # the file is deleted, every one of them would point at nothing, so drop them all.
    updated = [a for a in current if a is not match and a.get("path") != match["path"]]

    with db_connection() as conn:
        with conn:
            conn.execute(
                "UPDATE notes SET attachments = ? WHERE id = ?",
                (json.dumps(updated), note_id),
            )

    sync_note_to_index(note_id)  # drop the removed attachment's row from the index (#150)
    regenerate_overview(note["project_id"])  # the attachment is gone from the overview (#153)

    # A file another note still points at (an import before the #164 review copied the
    # source note's entries, paths included) belongs to that note: only the reference goes.
    shared = paths_referenced_by_other_notes(note_id)
    file_path = Path(match["path"])
    sibling = _generated_sibling(match, file_path)
    kept: list[str] = []
    leftovers: list[str] = []
    for path in (file_path, sibling):
        if path is None or not path.exists():
            continue
        if str(path) in shared:
            kept.append(str(path))
            continue
        try:
            path.unlink()
        except OSError as exc:
            leftovers.append(f"{path} ({exc})")
    if leftovers:
        raise OSError(
            f"Attachment '{file_name}' was removed from the note, but these files could not "
            f"be deleted and remain on disk: {'; '.join(leftovers)}"
        )
    return {"kept_referenced_files": kept}


def reextract_attachments(dry_run: bool = True, project_id: int = 0) -> dict:
    """Regenerate text siblings and fill status/hash for attachments that predate
    #148/#149 — safely, never touching an original or a real attachment (project-hub#151).

    Processed are legacy entries (recorded without a ``text_status`` key) and entries whose
    extraction ``failed`` (for example because the converter could not load at the time), so
    a run after fixing the environment picks them up. Every other status is settled and left
    untouched. A second run changes no stored data (idempotent); an entry that fails again
    is simply reported again.

    For each processed entry:
    - ``<name>.md`` (the generated-sibling slot) is **protected** when it is itself a
      recorded attachment of the note — a real file such as ``x.pdf.md`` next to ``x.pdf``.
      Such an entry is reported under ``skipped`` and nothing is written or recorded for it;
      its own entry is still processed in turn.
    - for a ``failed`` entry, a file in its ``<name>.md`` slot was not generated by the
      plugin (a failed extraction writes none), so it is **protected** too and reported
      under ``skipped``.
    - a missing original, or an entry without a stored path, is reported under ``failed``
      and left as-is (never raised).
    - otherwise a stale generated sibling is removed and the extraction of #148/#149 is
      re-run on the untouched original; the entry gains ``sha256``/``text_status``/
      ``text_path`` and the note is re-indexed (#150).

    ``dry_run`` (the default) reports the planned buckets without touching disk or the DB;
    ``dry_run=False`` applies the changes. ``project_id`` limits the sweep to one project
    (``0`` = every project).

    A regenerated sibling is derived data: the original is never modified, so even if a
    re-extraction later fails it can always be run again. Only derived siblings are ever
    deleted, and only when their slot is not a recorded attachment.

    Returns ``{"dry_run", "regenerated": [{"note_id","name","text_status"}],
    "skipped": [{"note_id","name","reason"}], "failed": [{"note_id","name","error"}]}``.
    On a dry run each ``regenerated`` entry's ``text_status`` is ``None`` (not yet run).
    """
    regenerated: list[dict] = []
    skipped: list[dict] = []
    failed: list[dict] = []

    with db_connection() as conn:
        if project_id:
            rows = conn.execute(
                "SELECT id, attachments FROM notes WHERE project_id = ?", (project_id,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT id, attachments FROM notes").fetchall()
    notes = [(row["id"], json.loads(row["attachments"])) for row in rows]

    for note_id, atts in notes:
        recorded_names = {a.get("name") for a in atts}
        changed = False
        for att in atts:
            status = att.get("text_status")
            if status is not None and status != "failed":
                continue  # a settled #149 record — nothing to do
            name = att.get("name")
            path_str = att.get("path") or ""
            original = Path(path_str)
            if not path_str or not original.name:
                failed.append({"note_id": note_id, "name": name, "error": "no stored file path"})
                continue
            sibling = original.with_name(original.name + ".md")
            if sibling.name in recorded_names:
                skipped.append({
                    "note_id": note_id, "name": name,
                    "reason": "sibling slot is itself a recorded attachment",
                })
                continue
            if status == "failed" and sibling.exists():
                # A failed #149 entry never generated a sibling, so a file in its slot was
                # put there by someone else: never delete or overwrite it.
                skipped.append({
                    "note_id": note_id, "name": name,
                    "reason": "sibling slot is occupied by a file the plugin did not generate",
                })
                continue
            if not original.exists():
                failed.append({
                    "note_id": note_id, "name": name,
                    "error": f"original file missing: {original}",
                })
                continue
            if dry_run:
                regenerated.append({"note_id": note_id, "name": name, "text_status": None})
                continue
            try:
                # Remove the stale generated sibling so _convert_to_markdown_sibling, which
                # refuses to overwrite, can write a fresh one. Protected slots never reach
                # here, so this only ever deletes derived data.
                if sibling.exists():
                    sibling.unlink()
                text_status, text_path = _convert_to_markdown_sibling(original)
                att["sha256"] = _sha256_file(original)
                att["text_status"] = text_status
                att["text_path"] = text_path
                changed = True
                regenerated.append({"note_id": note_id, "name": name, "text_status": text_status})
            except OSError as exc:
                failed.append({"note_id": note_id, "name": name, "error": str(exc)})

        if changed:
            with db_connection() as conn:
                with conn:
                    conn.execute(
                        "UPDATE notes SET attachments = ? WHERE id = ?",
                        (json.dumps(atts), note_id),
                    )
            sync_note_to_index(note_id)  # refresh the index with the re-extracted text (#150)

    return {"dry_run": dry_run, "regenerated": regenerated, "skipped": skipped, "failed": failed}
