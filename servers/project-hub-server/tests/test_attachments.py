"""Tests for file attachment operations on notes."""
from __future__ import annotations

import hashlib
import json
import re
import sys
import tempfile
from email.message import EmailMessage
from pathlib import Path

import pytest
from tools import attachments as attachments_module
from tools.attachments import (
    _convert_to_markdown_sibling,
    attach_file,
    attach_files,
    list_attachments,
    remove_attachment,
)
from tools.eml_extract import EmlParseError, extract_eml_text
from tools.notes import add_note, get_note
from tools.projects import create_project


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr("tools.projects.get_docs_root", lambda: tmp_path)
    return create_project("Attach Project")


@pytest.fixture
def note(project):
    return add_note(project["id"], "Test Note", "Content here")


# pytest's tmp_path fixture always lives under the OS temp dir (/tmp on POSIX,
# %TEMP% on Windows) — use the same OS-correct root here instead of hardcoding
# the POSIX path, or sample_file (built on tmp_path) fails relative_to() on Windows.
# .resolve() matters on Windows: tempfile.gettempdir() can return an 8.3 short
# path (e.g. RUNNER~1) while attach_file() resolves the source file to its long
# canonical form — relative_to() needs both sides in the same form to match.
_HOME = Path(tempfile.gettempdir()).resolve()


@pytest.fixture
def sample_file(tmp_path):
    f = tmp_path / "report.pdf"
    f.write_bytes(b"PDF content" * 100)
    return f


# --- attach_file ---

def test_attach_file_copies_to_attachments_folder(project, note, sample_file):
    result = attach_file(note["id"], str(sample_file), home_override=_HOME)

    assert result["name"] == "report.pdf"
    assert Path(result["path"]).exists()
    assert Path(result["path"]).name == "report.pdf"
    assert "attachments" in str(result["path"])


def test_attach_file_original_untouched(project, note, sample_file):
    attach_file(note["id"], str(sample_file), home_override=_HOME)

    assert sample_file.exists()


def test_attach_file_stores_reference_in_db(project, note, sample_file):
    attach_file(note["id"], str(sample_file), home_override=_HOME)

    updated = get_note(note["id"])
    attachments = json.loads(updated["attachments"])
    assert len(attachments) == 1
    assert attachments[0]["name"] == "report.pdf"


def test_attach_file_returns_size(project, note, sample_file):
    result = attach_file(note["id"], str(sample_file), home_override=_HOME)

    assert result["size"] == sample_file.stat().st_size


def test_attach_file_multiple_files(project, note, tmp_path):
    f1 = tmp_path / "doc1.txt"
    f2 = tmp_path / "doc2.txt"
    f1.write_text("first")
    f2.write_text("second")

    attach_file(note["id"], str(f1), home_override=_HOME)
    attach_file(note["id"], str(f2), home_override=_HOME)

    updated = get_note(note["id"])
    attachments = json.loads(updated["attachments"])
    assert len(attachments) == 2
    names = {a["name"] for a in attachments}
    assert names == {"doc1.txt", "doc2.txt"}


def test_attach_file_same_basename_different_sources_does_not_collide(project, note, tmp_path):
    # Two different physical files sharing a basename (e.g. "invoice.pdf" from
    # Downloads/ and Desktop/) must not silently overwrite each other on disk
    # while the DB ends up with two entries pointing at the same, now-wrong file.
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    f1 = dir_a / "invoice.pdf"
    f2 = dir_b / "invoice.pdf"
    f1.write_text("first invoice")
    f2.write_text("second invoice")

    result1 = attach_file(note["id"], str(f1), home_override=_HOME)
    result2 = attach_file(note["id"], str(f2), home_override=_HOME)

    assert result1["path"] != result2["path"]
    assert result1["name"] != result2["name"]
    assert Path(result1["path"]).read_text() == "first invoice"
    assert Path(result2["path"]).read_text() == "second invoice"

    attachments = list_attachments(note["id"])
    assert len(attachments) == 2
    assert {a["name"] for a in attachments} == {result1["name"], result2["name"]}


def test_attach_file_same_basename_disambiguates_with_counter(project, note, tmp_path):
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_c = tmp_path / "c"
    dir_a.mkdir()
    dir_b.mkdir()
    dir_c.mkdir()
    for d, content in [(dir_a, "one"), (dir_b, "two"), (dir_c, "three")]:
        (d / "same.txt").write_text(content)

    r1 = attach_file(note["id"], str(dir_a / "same.txt"), home_override=_HOME)
    r2 = attach_file(note["id"], str(dir_b / "same.txt"), home_override=_HOME)
    r3 = attach_file(note["id"], str(dir_c / "same.txt"), home_override=_HOME)

    assert r1["name"] == "same.txt"
    assert r2["name"] == "same-2.txt"
    assert r3["name"] == "same-3.txt"


def test_attach_file_note_not_found(tmp_path):
    f = tmp_path / "x.txt"
    f.write_text("x")

    with pytest.raises(ValueError, match="Note not found"):
        attach_file(99999, str(f))


def test_attach_file_source_not_found(project, note):
    with pytest.raises(FileNotFoundError):
        attach_file(note["id"], "/nonexistent/file.pdf")


def test_attach_file_path_traversal_blocked(project, note, tmp_path):
    evil = tmp_path / "evil.sh"
    evil.write_text("rm -rf /")

    with pytest.raises(ValueError, match="[Pp]ath"):
        attach_file(note["id"], str(evil), home_override=Path("/different/root"))


def test_attach_file_warns_large_file(project, note, tmp_path, capsys):
    big = tmp_path / "big.bin"
    big.write_bytes(b"x" * (11 * 1024 * 1024))  # 11 MB

    attach_file(note["id"], str(big), home_override=_HOME)

    captured = capsys.readouterr()
    assert "10" in captured.err or "10" in captured.out or "MB" in captured.err or "MB" in captured.out


# --- attach_files (batch, project-hub#134) ---

def test_attach_files_copies_all(project, note, tmp_path):
    f1 = tmp_path / "doc1.txt"
    f2 = tmp_path / "doc2.txt"
    f1.write_text("first")
    f2.write_text("second")

    result = attach_files(note["id"], [str(f1), str(f2)], home_override=_HOME)

    assert result["failed"] == []
    assert {a["name"] for a in result["attached"]} == {"doc1.txt", "doc2.txt"}
    for a in result["attached"]:
        assert Path(a["path"]).exists()

    updated = get_note(note["id"])
    assert len(json.loads(updated["attachments"])) == 2


def test_attach_files_creates_markdown_siblings(project, note, tmp_path):
    f1 = tmp_path / "report.txt"
    f1.write_text("important content")

    result = attach_files(note["id"], [str(f1)], home_override=_HOME)

    sibling = Path(result["attached"][0]["path"]).with_name("report.txt.md")
    assert sibling.exists()


def test_attach_files_disambiguates_same_basename_within_batch(project, note, tmp_path):
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    (dir_a / "same.txt").write_text("first")
    (dir_b / "same.txt").write_text("second")

    result = attach_files(
        note["id"], [str(dir_a / "same.txt"), str(dir_b / "same.txt")], home_override=_HOME
    )

    assert result["failed"] == []
    names = {a["name"] for a in result["attached"]}
    assert names == {"same.txt", "same-2.txt"}


def test_attach_files_one_missing_path_does_not_abort_batch(project, note, tmp_path):
    good = tmp_path / "good.txt"
    good.write_text("ok")

    result = attach_files(
        note["id"], [str(good), "/nonexistent/missing.txt"], home_override=_HOME
    )

    assert len(result["attached"]) == 1
    assert result["attached"][0]["name"] == "good.txt"
    assert len(result["failed"]) == 1
    assert result["failed"][0]["path"] == "/nonexistent/missing.txt"
    assert "not found" in result["failed"][0]["error"].lower()

    # the good file must still be reflected in the DB despite the other failure
    updated = get_note(note["id"])
    assert len(json.loads(updated["attachments"])) == 1


def test_attach_files_path_traversal_on_one_file_does_not_abort_batch(project, note, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    good = home / "good.txt"
    good.write_text("ok")
    evil = tmp_path / "evil.sh"  # outside `home`
    evil.write_text("rm -rf /")

    result = attach_files(note["id"], [str(good), str(evil)], home_override=home)

    assert len(result["attached"]) == 1
    assert result["attached"][0]["name"] == "good.txt"
    assert len(result["failed"]) == 1
    assert result["failed"][0]["path"] == str(evil)
    assert "path" in result["failed"][0]["error"].lower()


def test_attach_files_empty_list(project, note):
    result = attach_files(note["id"], [], home_override=_HOME)

    assert result == {"attached": [], "failed": []}
    updated = get_note(note["id"])
    assert json.loads(updated["attachments"]) == []


def test_attach_files_note_not_found(tmp_path):
    f = tmp_path / "x.txt"
    f.write_text("x")

    with pytest.raises(ValueError, match="Note not found"):
        attach_files(99999, [str(f)], home_override=_HOME)


def test_attach_files_rejects_directory_input(project, note, tmp_path):
    # Regression: exists() is true for directories too, and #134 was specifically about
    # someone handing over a *folder*. Without an is_file() check, shutil.copy2() would
    # raise an ugly "[Errno 21] Is a directory" — or, on a FIFO, hang forever.
    a_dir = tmp_path / "some_folder"
    a_dir.mkdir()

    result = attach_files(note["id"], [str(a_dir)], home_override=_HOME)

    assert result["attached"] == []
    assert len(result["failed"]) == 1
    assert result["failed"][0]["path"] == str(a_dir)


def test_attach_files_deduplicates_same_resolved_path(project, note, tmp_path):
    f = tmp_path / "dup.txt"
    f.write_text("once")

    result = attach_files(note["id"], [str(f), str(f)], home_override=_HOME)

    assert result["failed"] == []
    assert len(result["attached"]) == 1
    assert result["attached"][0]["name"] == "dup.txt"


def test_attach_files_deduplicates_path_equivalent_but_different_strings(project, note, tmp_path):
    # Dedup must compare *resolved* paths, not raw input strings — prove it with two
    # differently-spelled paths that resolve to the same file.
    sub = tmp_path / "sub"
    sub.mkdir()
    f = sub / "dup.txt"
    f.write_text("once")

    literal = str(f)
    via_dotdot = str(tmp_path / "sub" / ".." / "sub" / "dup.txt")
    assert literal != via_dotdot  # sanity: genuinely different strings

    result = attach_files(note["id"], [literal, via_dotdot], home_override=_HOME)

    assert result["failed"] == []
    assert len(result["attached"]) == 1


def test_attach_files_rejects_hidden_dotfile_path(project, note, tmp_path):
    # Defense in depth: preservation is now mandatory and folder-shaped (project-hub#134
    # follow-up), so guard against sweeping up dotfiles like ~/.ssh/id_rsa or
    # ~/.aws/credentials when a broad path gets passed through.
    hidden_dir = tmp_path / ".secret"
    hidden_dir.mkdir()
    secret = hidden_dir / "id_rsa"
    secret.write_text("private key material")

    result = attach_files(note["id"], [str(secret)], home_override=_HOME)

    assert result["attached"] == []
    assert len(result["failed"]) == 1
    assert result["failed"][0]["path"] == str(secret)


def test_attach_files_rejects_hidden_target_via_visible_symlink(project, note, tmp_path):
    # Symlink-laundering: an innocuous-looking, non-hidden path must not bypass the
    # hidden-dotfile guard just because the *symlink itself* isn't hidden — the check
    # must apply to the resolved target, not the input string.
    hidden_dir = tmp_path / ".secret"
    hidden_dir.mkdir()
    target = hidden_dir / "id_rsa"
    target.write_text("private key material")
    link = tmp_path / "innocuous_link.txt"
    link.symlink_to(target)

    result = attach_files(note["id"], [str(link)], home_override=_HOME)

    assert result["attached"] == []
    assert len(result["failed"]) == 1


def test_attach_files_rejects_symlink_escaping_home(project, note, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("not under home")
    link = home / "link.txt"
    link.symlink_to(outside)

    result = attach_files(note["id"], [str(link)], home_override=home)

    assert result["attached"] == []
    assert len(result["failed"]) == 1


def test_attach_file_rejects_directory_input(project, note, tmp_path):
    a_dir = tmp_path / "some_folder"
    a_dir.mkdir()

    with pytest.raises(ValueError, match="[Dd]irectory|regular file"):
        attach_file(note["id"], str(a_dir), home_override=_HOME)


# --- list_attachments ---

def test_list_attachments_empty(note):
    result = list_attachments(note["id"])
    assert result == []


def test_list_attachments_returns_file_info(project, note, sample_file):
    attach_file(note["id"], str(sample_file), home_override=_HOME)

    result = list_attachments(note["id"])
    assert len(result) == 1
    assert result[0]["name"] == "report.pdf"
    assert "path" in result[0]
    assert "size" in result[0]


def test_list_attachments_note_not_found():
    with pytest.raises(ValueError, match="Note not found"):
        list_attachments(99999)


# --- remove_attachment ---

def test_remove_attachment_deletes_file(project, note, sample_file):
    info = attach_file(note["id"], str(sample_file), home_override=_HOME)
    copied_path = Path(info["path"])

    remove_attachment(note["id"], "report.pdf", confirm=True)

    assert not copied_path.exists()


def test_remove_attachment_updates_db(project, note, sample_file):
    attach_file(note["id"], str(sample_file), home_override=_HOME)

    remove_attachment(note["id"], "report.pdf", confirm=True)

    updated = get_note(note["id"])
    attachments = json.loads(updated["attachments"])
    assert attachments == []


def test_remove_attachment_removes_only_the_matching_disambiguated_entry(project, note, tmp_path):
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    (dir_a / "same.txt").write_text("first")
    (dir_b / "same.txt").write_text("second")

    r1 = attach_file(note["id"], str(dir_a / "same.txt"), home_override=_HOME)
    r2 = attach_file(note["id"], str(dir_b / "same.txt"), home_override=_HOME)

    remove_attachment(note["id"], r1["name"], confirm=True)

    assert not Path(r1["path"]).exists()
    assert Path(r2["path"]).exists()
    assert Path(r2["path"]).read_text() == "second"
    remaining = list_attachments(note["id"])
    assert len(remaining) == 1
    assert remaining[0]["name"] == r2["name"]


def test_remove_attachment_deletes_markdown_sibling(project, note, tmp_path):
    f = tmp_path / "report.txt"
    f.write_text("important content")
    info = attach_file(note["id"], str(f), home_override=_HOME)
    sibling = Path(info["path"]).with_name("report.txt.md")
    assert sibling.exists()

    remove_attachment(note["id"], "report.txt", confirm=True)

    assert not sibling.exists()


def test_remove_attachment_no_sibling_present_does_not_raise(project, note, sample_file):
    # sample_file's fake "PDF" content produces no markdown sibling (not real PDF
    # bytes) — removal must still succeed without erroring on a missing sibling.
    attach_file(note["id"], str(sample_file), home_override=_HOME)

    remove_attachment(note["id"], "report.pdf", confirm=True)  # must not raise


def test_remove_attachment_not_found_raises(project, note):
    with pytest.raises(ValueError, match="[Nn]ot found"):
        remove_attachment(note["id"], "missing.pdf", confirm=True)


def test_remove_attachment_note_not_found():
    with pytest.raises(ValueError, match="Note not found"):
        remove_attachment(99999, "x.pdf", confirm=True)


# --- remove_attachment: confirmation guard (project-hub#126) ---

def test_remove_attachment_without_confirm_raises_and_keeps_everything(project, note, tmp_path):
    f = tmp_path / "contract.txt"
    f.write_text("signed contract")
    info = attach_file(note["id"], str(f), home_override=_HOME)
    sibling = Path(info["text_path"])

    with pytest.raises(ValueError, match="without user confirmation"):
        remove_attachment(note["id"], "contract.txt", confirm=False)

    assert Path(info["path"]).exists()
    assert sibling.exists()
    assert [a["name"] for a in list_attachments(note["id"])] == ["contract.txt"]


def test_remove_attachment_requires_confirm_argument(project, note, sample_file):
    attach_file(note["id"], str(sample_file), home_override=_HOME)
    with pytest.raises(TypeError):
        remove_attachment(note["id"], "report.pdf")  # type: ignore[call-arg]


def test_remove_attachment_confirm_is_keyword_only(project, note, sample_file):
    attach_file(note["id"], str(sample_file), home_override=_HOME)
    with pytest.raises(TypeError):
        remove_attachment(note["id"], "report.pdf", True)  # type: ignore[misc]


@pytest.mark.parametrize("value", [1, "yes", "true", [True]])
def test_remove_attachment_truthy_non_true_confirm_is_refused(project, note, sample_file, value):
    info = attach_file(note["id"], str(sample_file), home_override=_HOME)
    with pytest.raises(ValueError, match="without user confirmation"):
        remove_attachment(note["id"], "report.pdf", confirm=value)
    assert Path(info["path"]).exists()


def test_remove_attachment_checks_confirm_before_looking_up_the_note():
    # A missing confirmation is reported even for a note that does not exist: the guard
    # runs before any lookup, so it can never be skipped by an error path.
    with pytest.raises(ValueError, match="without user confirmation"):
        remove_attachment(99999, "x.pdf", confirm=False)


@pytest.mark.fts
def test_remove_attachment_updates_db_and_index_before_deleting_files(project, note, tmp_path, monkeypatch):
    # If deleting the file fails, the DB and the index must already be updated: the result is
    # an orphaned but recoverable file, never a DB entry pointing at a deleted document.
    from tools.search import search_notes

    f = tmp_path / "decision.md"
    f.write_text("zebraquokka decision text")
    info = attach_file(note["id"], str(f), home_override=_HOME)
    # Prove the index held the attachment, so "no hit afterwards" means something.
    assert [r for r in search_notes("zebraquokka") if r["source_type"] == "attachment"]
    overview = Path(project["docs_path"]) / "_overview.md"
    assert "decision.md" in overview.read_text(encoding="utf-8")

    def failing_unlink(self, missing_ok=False):
        raise OSError("simulated unlink failure")

    # A scoped patch: monkeypatch.undo() would also revert the conftest's DB redirection.
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", failing_unlink)
        with pytest.raises(OSError, match="simulated unlink failure") as excinfo:
            remove_attachment(note["id"], "decision.md", confirm=True)

    assert list_attachments(note["id"]) == []
    assert Path(info["path"]).exists()
    assert [r for r in search_notes("zebraquokka") if r["source_type"] == "attachment"] == []
    assert "decision.md" not in overview.read_text(encoding="utf-8")
    # The error tells the user where the file that could not be deleted is left.
    assert info["path"] in str(excinfo.value)


def test_remove_attachment_reports_a_text_sibling_that_could_not_be_deleted(project, note, tmp_path, monkeypatch):
    f = tmp_path / "report.txt"
    f.write_text("important content")
    info = attach_file(note["id"], str(f), home_override=_HOME)
    sibling = Path(info["text_path"])
    assert sibling != Path(info["path"])

    real_unlink = Path.unlink

    def unlink_failing_for_sibling(self, missing_ok=False):
        if self == sibling:
            raise OSError("simulated sibling unlink failure")
        return real_unlink(self, missing_ok=missing_ok)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", unlink_failing_for_sibling)
        with pytest.raises(OSError, match="simulated sibling unlink failure") as excinfo:
            remove_attachment(note["id"], "report.txt", confirm=True)

    assert not Path(info["path"]).exists()
    assert sibling.exists()
    assert list_attachments(note["id"]) == []
    assert str(sibling) in str(excinfo.value)


def test_remove_attachment_still_deletes_the_sibling_when_the_original_cannot_be_deleted(
    project, note, tmp_path, monkeypatch
):
    f = tmp_path / "report.txt"
    f.write_text("important content")
    info = attach_file(note["id"], str(f), home_override=_HOME)
    original = Path(info["path"])
    sibling = Path(info["text_path"])
    assert sibling != original

    real_unlink = Path.unlink

    def unlink_failing_for_original(self, missing_ok=False):
        if self == original:
            raise OSError("simulated original unlink failure")
        return real_unlink(self, missing_ok=missing_ok)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", unlink_failing_for_original)
        with pytest.raises(OSError, match="simulated original unlink failure") as excinfo:
            remove_attachment(note["id"], "report.txt", confirm=True)

    assert original.exists()
    assert not sibling.exists()
    assert list_attachments(note["id"]) == []
    assert str(original) in str(excinfo.value)
    assert str(sibling) not in str(excinfo.value)


def test_remove_attachment_drops_legacy_duplicate_entries_of_the_same_file(project, note, sample_file):
    # Before #79, attaching the same file twice stored two entries with the same name and
    # path. Removing one deletes the shared file, so no entry may be left pointing at it.
    from tools.db import db_connection

    info = attach_file(note["id"], str(sample_file), home_override=_HOME)
    entry = {"name": info["name"], "path": info["path"], "size": info["size"]}
    with db_connection() as conn:
        with conn:
            conn.execute(
                "UPDATE notes SET attachments = ? WHERE id = ?",
                (json.dumps([entry, dict(entry)]), note["id"]),
            )

    remove_attachment(note["id"], info["name"], confirm=True)

    assert not Path(info["path"]).exists()
    assert list_attachments(note["id"]) == []


def _share_entry_with_new_note(project, entry):
    """A second note whose attachment entry points at the same stored file, as an
    import before the #164 review left them (paths of the source project)."""
    from tools.db import db_connection

    other = add_note(project["id"], "Imported copy", "body")
    with db_connection() as conn:
        with conn:
            conn.execute(
                "UPDATE notes SET attachments = ? WHERE id = ?",
                (json.dumps([entry]), other["id"]),
            )
    return other


def test_remove_attachment_keeps_a_file_another_note_still_references(project, note, tmp_path):
    f = tmp_path / "contract.txt"
    f.write_text("the only copy")
    info = attach_file(note["id"], str(f), home_override=_HOME)
    other = _share_entry_with_new_note(project, dict(info))

    result = remove_attachment(other["id"], "contract.txt", confirm=True)

    assert list_attachments(other["id"]) == []
    assert Path(info["path"]).exists()
    assert Path(info["text_path"]).exists()
    assert [a["name"] for a in list_attachments(note["id"])] == ["contract.txt"]
    assert sorted(result["kept_referenced_files"]) == sorted([info["path"], info["text_path"]])


def test_remove_attachment_keeps_a_legacy_sibling_another_note_still_references(project, note, tmp_path):
    # Legacy entries (no text_status) find their text by the <path>.md convention.
    f = tmp_path / "legacy.pdf"
    f.write_bytes(b"%PDF legacy")
    info = attach_file(note["id"], str(f), home_override=_HOME)
    sibling = Path(info["path"] + ".md")
    sibling.write_text("legacy extracted text")
    legacy = {"name": info["name"], "path": info["path"], "size": info["size"]}
    with db_connection() as conn:
        with conn:
            conn.execute(
                "UPDATE notes SET attachments = ? WHERE id = ?",
                (json.dumps([legacy]), note["id"]),
            )
    other = _share_entry_with_new_note(project, dict(legacy))

    result = remove_attachment(other["id"], info["name"], confirm=True)

    assert Path(info["path"]).exists()
    assert sibling.exists()
    assert sorted(result["kept_referenced_files"]) == sorted([info["path"], str(sibling)])


def test_a_note_with_corrupt_attachments_json_does_not_block_removal(project, note, sample_file):
    info = attach_file(note["id"], str(sample_file), home_override=_HOME)
    broken = add_note(project["id"], "Broken", "body")
    with db_connection() as conn:
        with conn:
            conn.execute(
                "UPDATE notes SET attachments = ? WHERE id = ?", ("not json", broken["id"])
            )

    result = remove_attachment(note["id"], info["name"], confirm=True)

    assert result == {"kept_referenced_files": []}
    assert not Path(info["path"]).exists()


def test_remove_attachment_reports_no_kept_files_for_an_unshared_attachment(note, sample_file):
    info = attach_file(note["id"], str(sample_file), home_override=_HOME)

    result = remove_attachment(note["id"], info["name"], confirm=True)

    assert result == {"kept_referenced_files": []}
    assert not Path(info["path"]).exists()


def test_tool_remove_attachment_reports_kept_files(project, note, tmp_path):
    import asyncio

    from server import mcp

    f = tmp_path / "contract.txt"
    f.write_text("the only copy")
    info = attach_file(note["id"], str(f), home_override=_HOME)
    other = _share_entry_with_new_note(project, dict(info))

    result = asyncio.run(
        mcp.call_tool(
            "tool_remove_attachment",
            {"note_id": other["id"], "file_name": "contract.txt", "confirm": True},
        )
    )

    payload = json.loads(result.content[0].text)
    assert payload["removed"] == "contract.txt"
    assert info["path"] in payload["kept_referenced_files"]
    assert Path(info["path"]).exists()


def test_tool_remove_attachment_requires_confirm_in_its_schema():
    from server import mcp

    tool = next(t for t in mcp._tool_manager.list_tools() if t.name == "tool_remove_attachment")
    assert "confirm" in tool.parameters["required"]
    assert tool.parameters["properties"]["confirm"]["type"] == "boolean"


def _call_remove_tool(arguments: dict) -> None:
    import asyncio

    from server import mcp

    asyncio.run(mcp.call_tool("tool_remove_attachment", arguments))


@pytest.mark.parametrize("value", ["yes", "true", "1", 1, "on", False])
def test_tool_remove_attachment_refuses_anything_but_true_through_mcp(project, note, sample_file, value):
    # The MCP layer validates arguments before the function runs; a lax bool would turn
    # "yes", "true", "1", 1 or "on" into True and delete the file (project-hub#126).
    from mcp.server.mcpserver.exceptions import ToolError

    info = attach_file(note["id"], str(sample_file), home_override=_HOME)
    with pytest.raises(ToolError):
        _call_remove_tool({"note_id": note["id"], "file_name": "report.pdf", "confirm": value})
    assert Path(info["path"]).exists()
    assert [a["name"] for a in list_attachments(note["id"])] == ["report.pdf"]


def test_tool_remove_attachment_without_confirm_is_refused_through_mcp(project, note, sample_file):
    from mcp.server.mcpserver.exceptions import ToolError

    info = attach_file(note["id"], str(sample_file), home_override=_HOME)
    with pytest.raises(ToolError):
        _call_remove_tool({"note_id": note["id"], "file_name": "report.pdf"})
    assert Path(info["path"]).exists()


def test_tool_remove_attachment_with_confirm_true_removes_through_mcp(project, note, sample_file):
    info = attach_file(note["id"], str(sample_file), home_override=_HOME)
    _call_remove_tool({"note_id": note["id"], "file_name": "report.pdf", "confirm": True})
    assert not Path(info["path"]).exists()
    assert list_attachments(note["id"]) == []


# --- get_note includes attachments ---

def test_get_note_includes_attachments_field(note):
    result = get_note(note["id"])
    assert "attachments" in result
    assert result["attachments"] == "[]"


# --- _get_markitdown ---

def test_get_markitdown_swallows_non_import_error(monkeypatch):
    # Regression: a broken native dependency (e.g. onnxruntime failing to load
    # its platform binary) raises OSError/RuntimeError from MarkItDown(), not
    # ImportError — _get_markitdown() must swallow that too, not just ImportError,
    # or attach_file() crashes after the file is already copied but before the
    # DB write, leaving an orphaned attachment with no DB reference.
    monkeypatch.setattr(attachments_module, "_markitdown", None)
    monkeypatch.setattr(attachments_module, "_markitdown_load_attempted", False)

    class _BrokenMarkItDown:
        def __init__(self):
            raise OSError("simulated broken onnxruntime native lib")

    fake_module = type(sys)("markitdown")
    fake_module.MarkItDown = _BrokenMarkItDown
    monkeypatch.setitem(sys.modules, "markitdown", fake_module)

    result = attachments_module._get_markitdown()

    assert result is None


def test_attach_file_survives_broken_markitdown_constructor(project, note, tmp_path, monkeypatch):
    # End-to-end version of the above: attach_file must still succeed (file copied,
    # DB updated) even if the markitdown backend is broken at instantiation time.
    monkeypatch.setattr(attachments_module, "_markitdown", None)
    monkeypatch.setattr(attachments_module, "_markitdown_load_attempted", False)

    class _BrokenMarkItDown:
        def __init__(self):
            raise OSError("simulated broken onnxruntime native lib")

    fake_module = type(sys)("markitdown")
    fake_module.MarkItDown = _BrokenMarkItDown
    monkeypatch.setitem(sys.modules, "markitdown", fake_module)

    f = tmp_path / "report.txt"
    f.write_text("important content")

    result = attach_file(note["id"], str(f), home_override=_HOME)

    assert Path(result["path"]).exists()
    assert list_attachments(note["id"]) == [result]


# --- _convert_to_markdown_sibling ---

def test_markdown_sibling_never_overwrites_existing_file(tmp_path):
    # Regression: a sibling write must not clobber a file that already occupies
    # its exact target name — e.g. a real attachment literally named "notes.md"
    # that was attached before some other attachment named "notes" whose
    # generated sibling would otherwise land on the exact same path.
    dest_dir = tmp_path / "attachments"
    dest_dir.mkdir()
    existing_md = dest_dir / "notes.md"
    existing_md.write_text("pre-existing real attachment, do not touch")

    dest = dest_dir / "notes"
    dest.write_text("some other convertible content")

    _convert_to_markdown_sibling(dest)

    assert existing_md.read_text() == "pre-existing real attachment, do not touch"


def test_attach_file_does_not_overwrite_attachment_via_sibling_collision(project, note, tmp_path):
    # End-to-end version: attach a real "notes.md" file first, then attach an
    # unrelated file named "notes" whose markdown sibling would collide with it.
    md_source = tmp_path / "notes.md"
    md_source.write_text("original markdown attachment")
    plain_source = tmp_path / "notes"
    plain_source.write_text("unrelated convertible content")

    attach_file(note["id"], str(md_source), home_override=_HOME)
    attach_file(note["id"], str(plain_source), home_override=_HOME)

    attachments = list_attachments(note["id"])
    md_attachment = next(a for a in attachments if a["name"] == "notes.md")
    assert Path(md_attachment["path"]).read_text() == "original markdown attachment"


def test_markdown_sibling_created_for_convertible_file(tmp_path):
    source = tmp_path / "notiz.txt"
    source.write_text("Hallo Welt")
    dest = tmp_path / "attachments" / "notiz.txt"
    dest.parent.mkdir()
    import shutil
    shutil.copy2(source, dest)

    _convert_to_markdown_sibling(dest)

    sibling = dest.with_name("notiz.txt.md")
    assert sibling.exists()
    assert sibling.read_text().strip() == "Hallo Welt"


def test_markdown_sibling_skipped_for_images(tmp_path):
    dest = tmp_path / "foto.png"
    dest.write_bytes(b"\x89PNG\r\n\x1a\nnot a real png")

    _convert_to_markdown_sibling(dest)

    assert not dest.with_name("foto.png.md").exists()


def test_markdown_sibling_skipped_for_already_markdown_file(tmp_path):
    dest = tmp_path / "bereits.md"
    dest.write_text("# Schon Markdown")

    _convert_to_markdown_sibling(dest)

    assert not dest.with_name("bereits.md.md").exists()


def test_markdown_conversion_failure_does_not_abort_copy(tmp_path, monkeypatch):
    # Regression: _convert_to_markdown_sibling promises "never raises" — a broken
    # markitdown install or a conversion error must not abort the attachment copy.
    def _boom(_path):
        raise RuntimeError("simulated conversion failure")

    monkeypatch.setattr(attachments_module, "_markitdown", type("M", (), {"convert": staticmethod(_boom)})())

    dest = tmp_path / "doc.pdf"
    dest.write_text("not really a pdf")

    _convert_to_markdown_sibling(dest)

    assert dest.exists()
    assert not dest.with_name("doc.pdf.md").exists()


def test_markdown_sibling_skipped_for_empty_conversion_result(tmp_path, monkeypatch):
    class _EmptyResult:
        markdown = "   \n  "

    monkeypatch.setattr(
        attachments_module, "_markitdown",
        type("M", (), {"convert": staticmethod(lambda _p: _EmptyResult())})(),
    )

    dest = tmp_path / "leer.pdf"
    dest.write_text("irrelevant")

    _convert_to_markdown_sibling(dest)

    assert not dest.with_name("leer.pdf.md").exists()


def test_attach_file_creates_markdown_sibling(project, note, tmp_path):
    f = tmp_path / "report.txt"
    f.write_text("important content")

    attach_file(note["id"], str(f), home_override=_HOME)

    attachments = list_attachments(note["id"])
    copied_path = Path(attachments[0]["path"])
    sibling = copied_path.with_name("report.txt.md")
    assert sibling.exists()
    assert sibling.read_text().strip() == "important content"


# --- reading status + content hash per attachment (project-hub#149) ---

def test_attach_file_records_text_status_extracted(project, note, tmp_path):
    f = tmp_path / "report.txt"
    f.write_text("important content")

    result = attach_file(note["id"], str(f), home_override=_HOME)

    assert result["text_status"] == "extracted"
    assert result["text_path"] is not None
    assert result["text_path"].endswith("report.txt.md")
    assert Path(result["text_path"]).exists()


def test_attach_file_records_sha256(project, note, tmp_path):
    f = tmp_path / "report.txt"
    f.write_text("important content")
    expected = hashlib.sha256(b"important content").hexdigest()

    result = attach_file(note["id"], str(f), home_override=_HOME)

    assert result["sha256"] == expected
    # persisted too
    stored = list_attachments(note["id"])[0]
    assert stored["sha256"] == expected


def test_attach_file_image_status(project, note, tmp_path):
    img = tmp_path / "foto.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nnot a real png")

    result = attach_file(note["id"], str(img), home_override=_HOME)

    assert result["text_status"] == "image"
    assert result["text_path"] is None


def test_attach_file_markdown_file_status_is_extracted_self(project, note, tmp_path):
    f = tmp_path / "readme.md"
    f.write_text("# Schon Markdown")

    result = attach_file(note["id"], str(f), home_override=_HOME)

    # The file is already readable text — its own copy is the text, no sibling.
    assert result["text_status"] == "extracted"
    assert result["text_path"] == result["path"]
    assert not Path(result["path"]).with_name("readme.md.md").exists()


def test_convert_sibling_returns_empty_status(tmp_path, monkeypatch):
    class _EmptyResult:
        markdown = "   \n  "

    monkeypatch.setattr(
        attachments_module, "_markitdown",
        type("M", (), {"convert": staticmethod(lambda _p: _EmptyResult())})(),
    )
    dest = tmp_path / "leer.pdf"
    dest.write_text("irrelevant")

    status, text_path = _convert_to_markdown_sibling(dest)

    assert status == "empty"
    assert text_path is None


def test_convert_sibling_returns_failed_on_conversion_error(tmp_path, monkeypatch):
    def _boom(_path):
        raise RuntimeError("simulated conversion failure")

    monkeypatch.setattr(
        attachments_module, "_markitdown",
        type("M", (), {"convert": staticmethod(_boom)})(),
    )
    dest = tmp_path / "doc.pdf"
    dest.write_text("not really a pdf")

    status, text_path = _convert_to_markdown_sibling(dest)

    assert status == "failed"
    assert text_path is None


def test_convert_sibling_returns_unsupported_for_unsupported_format(tmp_path, monkeypatch):
    # MarkItDown raises UnsupportedFormatException when no converter accepts the file;
    # that must map to `unsupported`, distinct from a real conversion `failed`. Matched
    # by class name, so a stand-in exception of that name is enough to prove the mapping.
    class UnsupportedFormatException(Exception):
        pass

    def _unsupported(_path):
        raise UnsupportedFormatException("no converter accepts .xyz")

    monkeypatch.setattr(
        attachments_module, "_markitdown",
        type("M", (), {"convert": staticmethod(_unsupported)})(),
    )
    dest = tmp_path / "weird.xyz"
    dest.write_text("mystery bytes")

    status, text_path = _convert_to_markdown_sibling(dest)

    assert status == "unsupported"
    assert text_path is None


def test_convert_sibling_returns_extracted_with_sibling_path(tmp_path):
    source = tmp_path / "notiz.txt"
    source.write_text("Hallo Welt")
    dest = tmp_path / "attachments" / "notiz.txt"
    dest.parent.mkdir()
    import shutil
    shutil.copy2(source, dest)

    status, text_path = _convert_to_markdown_sibling(dest)

    assert status == "extracted"
    assert text_path == str(dest.with_name("notiz.txt.md"))


def test_attach_file_duplicate_bytes_under_other_name_returns_hint(project, note, tmp_path):
    first = tmp_path / "invoice.pdf"
    second = tmp_path / "copy-of-invoice.pdf"
    first.write_bytes(b"identical bytes")
    second.write_bytes(b"identical bytes")

    r1 = attach_file(note["id"], str(first), home_override=_HOME)
    r2 = attach_file(note["id"], str(second), home_override=_HOME)

    assert "duplicate_of" not in r1
    assert r2["duplicate_of"] == r1["path"]
    # the hint must not be persisted into the stored attachment entries
    for stored in list_attachments(note["id"]):
        assert "duplicate_of" not in stored


def test_attach_file_distinct_bytes_no_duplicate_hint(project, note, tmp_path):
    a = tmp_path / "a.txt"
    b = tmp_path / "b.txt"
    a.write_text("alpha")
    b.write_text("beta")

    attach_file(note["id"], str(a), home_override=_HOME)
    r2 = attach_file(note["id"], str(b), home_override=_HOME)

    assert "duplicate_of" not in r2


def test_old_entry_without_keys_survives_list_and_remove(project, note, tmp_path):
    # Entries written before #149 only have name/path/size. list_attachments and
    # remove_attachment must not blow up on the missing text_status/text_path/sha256.
    from tools.db import db_connection
    legacy_file = tmp_path / "legacy.txt"
    legacy_file.write_text("old content")
    legacy_entry = {"name": "legacy.txt", "path": str(legacy_file), "size": 11}
    with db_connection() as conn:
        with conn:
            conn.execute(
                "UPDATE notes SET attachments = ? WHERE id = ?",
                (json.dumps([legacy_entry]), note["id"]),
            )

    listed = list_attachments(note["id"])
    assert listed == [legacy_entry]

    remove_attachment(note["id"], "legacy.txt", confirm=True)  # must not raise
    assert list_attachments(note["id"]) == []


def test_attach_files_reports_status_per_file(project, note, tmp_path):
    txt = tmp_path / "doc.txt"
    txt.write_text("readable text")
    png = tmp_path / "pic.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\nnope")

    result = attach_files(note["id"], [str(txt), str(png)], home_override=_HOME)

    assert result["failed"] == []
    by_name = {a["name"]: a for a in result["attached"]}
    assert by_name["doc.txt"]["text_status"] == "extracted"
    assert by_name["pic.png"]["text_status"] == "image"
    for a in result["attached"]:
        assert "sha256" in a


def test_attach_files_duplicate_within_batch_flags_second(project, note, tmp_path):
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    (dir_a / "x.txt").write_bytes(b"same payload")
    (dir_b / "y.txt").write_bytes(b"same payload")

    result = attach_files(
        note["id"], [str(dir_a / "x.txt"), str(dir_b / "y.txt")], home_override=_HOME
    )

    assert result["failed"] == []
    by_name = {a["name"]: a for a in result["attached"]}
    assert "duplicate_of" not in by_name["x.txt"]
    assert by_name["y.txt"]["duplicate_of"] == by_name["x.txt"]["path"]
    # not persisted
    for stored in list_attachments(note["id"]):
        assert "duplicate_of" not in stored


def test_attach_files_one_failing_file_does_not_abort_status_reporting(project, note, tmp_path):
    good = tmp_path / "good.txt"
    good.write_text("ok")

    result = attach_files(
        note["id"], [str(good), "/nonexistent/missing.txt"], home_override=_HOME
    )

    assert len(result["attached"]) == 1
    assert result["attached"][0]["text_status"] == "extracted"
    assert "sha256" in result["attached"][0]
    assert len(result["failed"]) == 1


# --- .eml clean-text extraction (project-hub#148) ---

def _build_rich_eml(pdf_payload: bytes = b"%PDF-1.4 fake") -> bytes:
    """Synthetic mail (no real data): HTML body with umlauts (serialized as
    quoted-printable/base64 by the stdlib), an inline PNG logo, and a PDF attachment."""
    msg = EmailMessage()
    msg["From"] = "Alice <alice@example.com>"
    msg["To"] = "Bob <bob@example.com>"
    msg["Cc"] = "Carol <carol@example.com>"
    msg["Date"] = "Mon, 01 Dec 2026 10:00:00 +0100"
    msg["Subject"] = "Entscheidung über Option Ä"
    msg.set_content(
        "<html><body><p>Grüße, die Entscheidung fällt für Option A — süß!</p></body></html>",
        subtype="html",
    )
    msg.add_attachment(
        b"\x89PNG\r\n\x1a\nFAKE-LOGO",
        maintype="image",
        subtype="png",
        filename="logo.png",
        disposition="inline",
    )
    msg.add_attachment(pdf_payload, maintype="application", subtype="pdf", filename="rechnung.pdf")
    return msg.as_bytes()


def test_eml_sibling_has_headers_umlauts_and_attachment_text(tmp_path):
    dest_dir = tmp_path / "attachments"
    dest_dir.mkdir()
    dest = dest_dir / "mail.eml"
    dest.write_bytes(_build_rich_eml())

    text = extract_eml_text(
        dest, convert_attachment=lambda payload, name: "RECHNUNG GESAMT 42 EUR"
    )

    # readable header block
    assert "**From:** Alice <alice@example.com>" in text
    assert "**Cc:** Carol <carol@example.com>" in text
    assert "Entscheidung über Option Ä" in text
    # decoded body with real umlauts (not quoted-printable, not HTML tags)
    assert "Grüße, die Entscheidung fällt für Option A" in text
    assert "=C3=" not in text
    assert "<p>" not in text
    # PDF attachment section present; inline image skipped
    assert "## Anhang: rechnung.pdf (application/pdf)" in text
    assert "RECHNUNG GESAMT 42 EUR" in text
    assert "logo.png" not in text


def test_eml_sibling_has_no_base64_and_is_small(tmp_path):
    raw = _build_rich_eml(pdf_payload=bytes(50_000))  # large zero-filled "PDF"
    dest = tmp_path / "big.eml"
    dest.write_bytes(raw)

    text = extract_eml_text(
        dest, convert_attachment=lambda payload, name: "RECHNUNG 42"
    )

    assert len(text) < 0.05 * len(raw)
    # no long base64 run leaked into the sibling
    assert re.search(r"[A-Za-z0-9+/]{200}", text) is None


def test_eml_plain_text_body(tmp_path):
    msg = EmailMessage()
    msg["From"] = "a@example.com"
    msg["Subject"] = "Nur Text"
    msg.set_content("Einfacher Körper ohne HTML.")
    dest = tmp_path / "plain.eml"
    dest.write_bytes(msg.as_bytes())

    text = extract_eml_text(dest)

    assert "Einfacher Körper ohne HTML." in text


def test_eml_multipart_alternative_prefers_plain(tmp_path):
    msg = EmailMessage()
    msg["From"] = "a@example.com"
    msg["Subject"] = "Alt"
    msg.set_content("Klartext-Variante mit Grüßen.")
    msg.add_alternative("<html><body><p>HTML-Variante</p></body></html>", subtype="html")
    dest = tmp_path / "alt.eml"
    dest.write_bytes(msg.as_bytes())

    text = extract_eml_text(dest)

    assert "Klartext-Variante mit Grüßen." in text
    assert "HTML-Variante" not in text


def test_eml_iso_8859_1_charset_decodes(tmp_path):
    raw = (
        b"From: a@example.com\r\n"
        b"Subject: Latin1\r\n"
        b"MIME-Version: 1.0\r\n"
        b"Content-Type: text/plain; charset=ISO-8859-1\r\n"
        b"Content-Transfer-Encoding: 8bit\r\n\r\n"
        + "Grüße aus München".encode("iso-8859-1")
        + b"\r\n"
    )
    dest = tmp_path / "latin1.eml"
    dest.write_bytes(raw)

    text = extract_eml_text(dest)

    assert "Grüße aus München" in text


# Deterministic corrupt input: no colon on the first line and no header/blank-line
# structure, so the stdlib parser recognizes no header at all (unlike os.urandom,
# which could by chance produce a parseable header line).
_CORRUPT_EML = b"\x00\x01\x02 binary junk without header structure \xff\xfe\x03" * 10


def test_eml_corrupt_raises_parse_error(tmp_path):
    dest = tmp_path / "broken.eml"
    dest.write_bytes(_CORRUPT_EML)

    with pytest.raises(EmlParseError):
        extract_eml_text(dest)


def test_convert_eml_sibling_corrupt_yields_failed_no_sibling(tmp_path):
    dest = tmp_path / "broken.eml"
    dest.write_bytes(_CORRUPT_EML)

    status, text_path = _convert_to_markdown_sibling(dest)

    assert status == "failed"
    assert text_path is None
    assert not dest.with_name("broken.eml.md").exists()


def test_convert_eml_sibling_extracted(tmp_path, monkeypatch):
    monkeypatch.setattr(
        attachments_module, "_extract_bytes_via_markitdown",
        lambda payload, name: "RECHNUNG GESAMT 42 EUR",
    )
    dest = tmp_path / "mail.eml"
    dest.write_bytes(_build_rich_eml())

    status, text_path = _convert_to_markdown_sibling(dest)

    assert status == "extracted"
    assert text_path == str(dest.with_name("mail.eml.md"))
    sibling_text = Path(text_path).read_text(encoding="utf-8")
    assert "Grüße, die Entscheidung fällt für Option A" in sibling_text
    assert "RECHNUNG GESAMT 42 EUR" in sibling_text


def test_convert_eml_sibling_never_overwrites_existing(tmp_path):
    dest = tmp_path / "mail.eml"
    dest.write_bytes(_build_rich_eml())
    existing = dest.with_name("mail.eml.md")
    existing.write_text("pre-existing, do not touch")

    status, text_path = _convert_to_markdown_sibling(dest)

    assert status == "failed"
    assert text_path is None
    assert existing.read_text() == "pre-existing, do not touch"


def test_attach_file_eml_records_extracted_status(project, note, tmp_path, monkeypatch):
    monkeypatch.setattr(
        attachments_module, "_extract_bytes_via_markitdown",
        lambda payload, name: "RECHNUNG GESAMT 42 EUR",
    )
    src = tmp_path / "decision.eml"
    src.write_bytes(_build_rich_eml())

    result = attach_file(note["id"], str(src), home_override=_HOME)

    assert result["text_status"] == "extracted"
    assert result["text_path"].endswith("decision.eml.md")
    sibling_text = Path(result["text_path"]).read_text(encoding="utf-8")
    assert "**Subject:** Entscheidung über Option Ä" in sibling_text
    assert "RECHNUNG GESAMT 42 EUR" in sibling_text


def test_extract_bytes_via_markitdown_roundtrips_real_text(tmp_path):
    # Proves the temp-file wiring to the real MarkItDown backend works for a
    # simple inner attachment (no fragile hand-crafted PDF needed).
    out = attachments_module._extract_bytes_via_markitdown(b"hallo welt inhalt", "note.txt")

    assert out is not None
    assert "hallo welt inhalt" in out


# --- review round 1 follow-ups ---

def _mail_with(**headers: str) -> EmailMessage:
    msg = EmailMessage()
    for key, value in headers.items():
        msg[key] = value
    return msg


def test_eml_unknown_body_charset_degrades_instead_of_failing(tmp_path):
    # A real-world label like "unknown-8bit" is no registered codec: get_content()
    # raises LookupError. That must not turn the whole mail into `failed`.
    raw = (
        b"From: a@example.com\r\n"
        b"Subject: Kaputter Zeichensatz\r\n"
        b"MIME-Version: 1.0\r\n"
        b"Content-Type: text/plain; charset=unknown-8bit\r\n\r\n"
        b"Lesbarer Teil der Nachricht\r\n"
    )
    dest = tmp_path / "badcharset.eml"
    dest.write_bytes(raw)

    text = extract_eml_text(dest)

    assert "**Subject:** Kaputter Zeichensatz" in text
    assert "Lesbarer Teil der Nachricht" in text


def test_eml_unknown_charset_attachment_does_not_drop_other_sections(tmp_path):
    # Hand-written MIME with a fixed boundary: EmailMessage refuses to build a part
    # with an unregistered charset, so the broken text part is spelled out directly.
    raw = (
        b"From: a@example.com\r\n"
        b"Subject: Zwei Anhaenge\r\n"
        b"MIME-Version: 1.0\r\n"
        b'Content-Type: multipart/mixed; boundary="B"\r\n\r\n'
        b"--B\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Hauptteil\r\n"
        b"--B\r\n"
        b'Content-Type: application/pdf\r\n'
        b'Content-Disposition: attachment; filename="gut.pdf"\r\n'
        b"Content-Transfer-Encoding: base64\r\n\r\n"
        b"JVBERiBmYWtl\r\n"
        b"--B\r\n"
        b"Content-Type: text/plain; charset=unknown-8bit\r\n"
        b'Content-Disposition: attachment; filename="kaputt.txt"\r\n\r\n'
        b"Text mit unbekanntem Zeichensatz\r\n"
        b"--B--\r\n"
    )
    dest = tmp_path / "mixed.eml"
    dest.write_bytes(raw)

    text = extract_eml_text(dest, convert_attachment=lambda payload, name: "PDF-INHALT")

    assert "Hauptteil" in text
    assert "## Anhang: gut.pdf (application/pdf)" in text
    assert "PDF-INHALT" in text
    assert "Text mit unbekanntem Zeichensatz" in text


def test_eml_nonstandard_headers_with_body_is_extracted(tmp_path):
    raw = b"X-Custom: 1\r\nX-Other: 2\r\n\r\nLesbarer Inhalt ohne Standardkopf.\r\n"
    dest = tmp_path / "fragment.eml"
    dest.write_bytes(raw)

    text = extract_eml_text(dest)

    assert "Lesbarer Inhalt ohne Standardkopf." in text


def test_eml_body_is_capped_with_marker(tmp_path):
    from tools import eml_extract as eml_module

    msg = _mail_with(From="a@example.com", Subject="Lang")
    msg.set_content("A" * (eml_module._BODY_TEXT_CAP + 5_000))
    dest = tmp_path / "long.eml"
    dest.write_bytes(msg.as_bytes())

    text = extract_eml_text(dest)

    assert eml_module._TRUNCATION_MARKER in text
    assert "A" * (eml_module._BODY_TEXT_CAP + 1) not in text


def test_eml_attachment_section_is_capped_with_marker(tmp_path):
    from tools import eml_extract as eml_module

    msg = _mail_with(From="a@example.com", Subject="Großer Anhang")
    msg.set_content("kurz")
    msg.add_attachment(b"%PDF", maintype="application", subtype="pdf", filename="gross.pdf")
    dest = tmp_path / "bigatt.eml"
    dest.write_bytes(msg.as_bytes())
    long_text = "B" * (eml_module._ATTACHMENT_TEXT_CAP + 500)

    text = extract_eml_text(dest, convert_attachment=lambda payload, name: long_text)

    assert eml_module._TRUNCATION_MARKER in text
    assert "B" * eml_module._ATTACHMENT_TEXT_CAP in text
    assert "B" * (eml_module._ATTACHMENT_TEXT_CAP + 1) not in text


def test_eml_number_of_attachment_sections_is_capped(tmp_path):
    from tools import eml_extract as eml_module

    msg = _mail_with(From="a@example.com", Subject="Viele Anhänge")
    msg.set_content("kurz")
    total = eml_module._MAX_ATTACHMENT_SECTIONS + 3
    for i in range(total):
        msg.add_attachment(f"Inhalt {i}", filename=f"teil-{i}.txt")
    dest = tmp_path / "many.eml"
    dest.write_bytes(msg.as_bytes())

    text = extract_eml_text(dest)

    assert text.count("## Anhang:") == eml_module._MAX_ATTACHMENT_SECTIONS
    assert "3 weitere Anhänge ausgelassen" in text


def test_eml_attachments_past_the_cap_are_not_converted(tmp_path):
    from tools import eml_extract as eml_module

    msg = _mail_with(From="a@example.com", Subject="Viele PDFs")
    msg.set_content("kurz")
    total = eml_module._MAX_ATTACHMENT_SECTIONS + 5
    for i in range(total):
        msg.add_attachment(b"%PDF", maintype="application", subtype="pdf", filename=f"d{i}.pdf")
    dest = tmp_path / "pdfs.eml"
    dest.write_bytes(msg.as_bytes())
    calls: list[str] = []

    def _convert(payload, name):
        calls.append(name)
        return f"Text {name}"

    text = extract_eml_text(dest, convert_attachment=_convert)

    assert len(calls) == eml_module._MAX_ATTACHMENT_SECTIONS
    assert "5 weitere Anhänge ausgelassen" in text


def test_eml_attachment_without_filename_gets_fallback_label(tmp_path):
    msg = _mail_with(From="a@example.com", Subject="Ohne Namen")
    msg.set_content("kurz")
    msg.add_attachment(b"%PDF", maintype="application", subtype="pdf")
    dest = tmp_path / "noname.eml"
    dest.write_bytes(msg.as_bytes())

    text = extract_eml_text(dest, convert_attachment=lambda payload, name: "INHALT")

    assert "## Anhang: (unbenannt) (application/pdf)" in text


def test_eml_unreadable_inner_attachment_emits_no_section(tmp_path):
    msg = _mail_with(From="a@example.com", Subject="Unlesbar")
    msg.set_content("kurz")
    msg.add_attachment(b"\x00\x01", maintype="application", subtype="octet-stream", filename="blob.bin")
    dest = tmp_path / "unreadable.eml"
    dest.write_bytes(msg.as_bytes())

    text = extract_eml_text(dest, convert_attachment=lambda payload, name: None)

    assert "## Anhang" not in text
    assert "kurz" in text


def test_eml_multipart_related_html_with_inline_image(tmp_path):
    msg = _mail_with(From="a@example.com", Subject="Related")
    msg.set_content("<html><body><p>Text neben dem Bild</p></body></html>", subtype="html")
    msg.add_related(b"\x89PNG\r\n\x1a\nLOGO", maintype="image", subtype="png", cid="<logo@x>")
    dest = tmp_path / "related.eml"
    dest.write_bytes(msg.as_bytes())

    text = extract_eml_text(dest)

    assert "Text neben dem Bild" in text
    assert "## Anhang" not in text


def test_eml_html_body_with_latin1_charset(tmp_path):
    raw = (
        b"From: a@example.com\r\n"
        b"Subject: HTML Latin1\r\n"
        b"MIME-Version: 1.0\r\n"
        b"Content-Type: text/html; charset=ISO-8859-1\r\n"
        b"Content-Transfer-Encoding: 8bit\r\n\r\n"
        + "<html><body><p>Grüße aus Köln</p></body></html>".encode("iso-8859-1")
        + b"\r\n"
    )
    dest = tmp_path / "html-latin1.eml"
    dest.write_bytes(raw)

    text = extract_eml_text(dest)

    assert "Grüße aus Köln" in text
    assert "<p>" not in text


def test_eml_forwarded_message_is_rendered(tmp_path):
    inner = _mail_with(From="inner@example.com", Subject="Ursprüngliche Entscheidung")
    inner.set_content("Wir nehmen Option B.")
    outer = _mail_with(From="outer@example.com", Subject="Fwd")
    outer.set_content("Siehe unten.")
    outer.add_attachment(inner)
    dest = tmp_path / "fwd.eml"
    dest.write_bytes(outer.as_bytes())

    text = extract_eml_text(dest)

    assert "Siehe unten." in text
    assert "Ursprüngliche Entscheidung" in text
    assert "Wir nehmen Option B." in text


def test_attach_file_duplicate_across_notes_in_same_project(project, tmp_path):
    note_a = add_note(project["id"], "Note A", "a")
    note_b = add_note(project["id"], "Note B", "b")
    first = tmp_path / "vertrag.pdf"
    second = tmp_path / "vertrag-kopie.pdf"
    first.write_bytes(b"same contract bytes")
    second.write_bytes(b"same contract bytes")

    r1 = attach_file(note_a["id"], str(first), home_override=_HOME)
    r2 = attach_file(note_b["id"], str(second), home_override=_HOME)

    assert r2["duplicate_of"] == r1["path"]
    assert "duplicate_of" not in list_attachments(note_b["id"])[0]


def test_attach_files_duplicate_of_attachment_in_other_note(project, tmp_path):
    note_a = add_note(project["id"], "Note A", "a")
    note_b = add_note(project["id"], "Note B", "b")
    first = tmp_path / "x.txt"
    second = tmp_path / "y.txt"
    first.write_bytes(b"identical payload")
    second.write_bytes(b"identical payload")

    r1 = attach_file(note_a["id"], str(first), home_override=_HOME)
    result = attach_files(note_b["id"], [str(second)], home_override=_HOME)

    assert result["attached"][0]["duplicate_of"] == r1["path"]
    assert "duplicate_of" not in list_attachments(note_b["id"])[0]


def test_attach_file_no_duplicate_hint_across_projects(tmp_path, monkeypatch):
    monkeypatch.setattr("tools.projects.get_docs_root", lambda: tmp_path)
    p1 = create_project("Projekt Eins")
    p2 = create_project("Projekt Zwei")
    n1 = add_note(p1["id"], "N1", "x")
    n2 = add_note(p2["id"], "N2", "y")
    f1 = tmp_path / "eins.txt"
    f2 = tmp_path / "zwei.txt"
    f1.write_bytes(b"shared bytes")
    f2.write_bytes(b"shared bytes")

    attach_file(n1["id"], str(f1), home_override=_HOME)
    r2 = attach_file(n2["id"], str(f2), home_override=_HOME)

    assert "duplicate_of" not in r2


def test_attach_file_empty_markdown_reports_empty(project, note, tmp_path):
    f = tmp_path / "leer.md"
    f.write_text("   \n\n  ")

    result = attach_file(note["id"], str(f), home_override=_HOME)

    assert result["text_status"] == "empty"
    assert result["text_path"] is None


def test_markdown_with_long_leading_whitespace_is_extracted(tmp_path):
    # The emptiness check reads in bounded chunks; text after more than one
    # chunk of leading whitespace must still count as text.
    dest = tmp_path / "spaet.md"
    dest.write_bytes(b" " * (attachments_module._HASH_CHUNK_BYTES * 2 + 7) + b"# Inhalt")

    status, text_path = _convert_to_markdown_sibling(dest)

    assert status == "extracted"
    assert text_path == str(dest)


def test_remove_attachment_does_not_delete_other_attachment_via_sibling_name(project, note, tmp_path):
    # "notes.md" is a real attachment; "notes" is attached afterwards and its
    # sibling write is refused (collision). Removing "notes" must not delete
    # the unrelated real "notes.md" attachment.
    md_source = tmp_path / "notes.md"
    md_source.write_text("echte Markdown-Datei")
    plain_source = tmp_path / "notes"
    plain_source.write_text("anderer Inhalt")

    md_info = attach_file(note["id"], str(md_source), home_override=_HOME)
    plain_info = attach_file(note["id"], str(plain_source), home_override=_HOME)
    assert plain_info["text_status"] == "failed"

    remove_attachment(note["id"], "notes", confirm=True)

    assert Path(md_info["path"]).exists()
    assert Path(md_info["path"]).read_text() == "echte Markdown-Datei"


def test_remove_attachment_legacy_entry_still_deletes_conventional_sibling(project, note, tmp_path):
    from tools.db import db_connection

    attach_dir = tmp_path / "legacy-dir"
    attach_dir.mkdir()
    legacy_file = attach_dir / "alt.pdf"
    legacy_file.write_text("x")
    legacy_sibling = attach_dir / "alt.pdf.md"
    legacy_sibling.write_text("alter Auszug")
    entry = {"name": "alt.pdf", "path": str(legacy_file), "size": 1}
    with db_connection() as conn:
        with conn:
            conn.execute(
                "UPDATE notes SET attachments = ? WHERE id = ?",
                (json.dumps([entry]), note["id"]),
            )

    remove_attachment(note["id"], "alt.pdf", confirm=True)

    assert not legacy_sibling.exists()


def test_extract_bytes_via_markitdown_removes_temp_file_when_write_fails(tmp_path, monkeypatch):
    created: list[Path] = []

    class _FailingTemp:
        def __init__(self, *args, **kwargs):
            path = tmp_path / "inner-tmp.pdf"
            path.write_bytes(b"")
            created.append(path)
            self.name = str(path)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def write(self, _data):
            raise OSError("simulated ENOSPC")

    monkeypatch.setattr(attachments_module.tempfile, "NamedTemporaryFile", _FailingTemp)
    monkeypatch.setattr(
        attachments_module, "_markitdown",
        type("M", (), {"convert": staticmethod(lambda _p: None)})(),
    )

    out = attachments_module._extract_bytes_via_markitdown(b"payload", "datei.pdf")

    assert out is None
    assert created and not created[0].exists()


# ---------------------------------------------------------------------------
# reextract_attachments — re-extract existing attachments safely (project-hub#151)
# ---------------------------------------------------------------------------

from tools.attachments import _get_attachments_dir, reextract_attachments  # noqa: E402
from tools.db import db_connection  # noqa: E402
from tools.search_index import search_index_rows  # noqa: E402


def _seed_legacy_attachments(note_id: int, entries: list[dict]) -> None:
    """Overwrite a note's attachments column with pre-#149 (legacy) entries, i.e.
    without text_status/text_path/sha256 — simulating a database that predates #148/#149.
    """
    with db_connection() as conn:
        with conn:
            conn.execute(
                "UPDATE notes SET attachments = ? WHERE id = ?",
                (json.dumps(entries), note_id),
            )


def _att_entries(note_id: int) -> list[dict]:
    return json.loads(get_note(note_id)["attachments"])


def _write_eml(path: Path, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["From"] = "sender@example.com"
    msg["To"] = "receiver@example.com"
    msg["Subject"] = subject
    msg.set_content(body)
    path.write_bytes(msg.as_bytes())


def test_reextract_dry_run_changes_nothing(project, note):
    att_dir = _get_attachments_dir(note)
    att_dir.mkdir(parents=True, exist_ok=True)
    eml = att_dir / "old.eml"
    _write_eml(eml, "Betreff", "Inhalt der alten Mail")
    raw_dump = att_dir / "old.eml.md"
    raw_dump.write_text("RAW MIME DUMP — content-type garbage", encoding="utf-8")
    _seed_legacy_attachments(note["id"], [{"name": "old.eml", "path": str(eml), "size": eml.stat().st_size}])

    before_db = _att_entries(note["id"])
    result = reextract_attachments(dry_run=True)

    assert result["dry_run"] is True
    assert any(r["name"] == "old.eml" for r in result["regenerated"])
    # Nothing on disk or in the DB changed.
    assert raw_dump.read_text(encoding="utf-8") == "RAW MIME DUMP — content-type garbage"
    assert _att_entries(note["id"]) == before_db


@pytest.mark.fts
def test_reextract_replaces_raw_eml_dump(project, note):
    att_dir = _get_attachments_dir(note)
    att_dir.mkdir(parents=True, exist_ok=True)
    eml = att_dir / "decision.eml"
    _write_eml(eml, "Entscheidung", "Wir nehmen Angebot B fuer das Teilzahlungsmodell.")
    raw_dump = att_dir / "decision.eml.md"
    raw_dump.write_text("Content-Type: multipart/mixed; boundary=junk", encoding="utf-8")
    _seed_legacy_attachments(note["id"], [{"name": "decision.eml", "path": str(eml), "size": eml.stat().st_size}])

    result = reextract_attachments(dry_run=False)

    # The raw dump is now clean extracted text, not the MIME garbage.
    cleaned = raw_dump.read_text(encoding="utf-8")
    assert "Content-Type" not in cleaned
    assert "Teilzahlungsmodell" in cleaned
    # The DB entry is upgraded to a full #149-style record.
    entry = next(a for a in _att_entries(note["id"]) if a["name"] == "decision.eml")
    assert entry["text_status"] == "extracted"
    assert entry["text_path"] == str(raw_dump)
    assert len(entry["sha256"]) == 64
    assert any(r["name"] == "decision.eml" and r["text_status"] == "extracted"
               for r in result["regenerated"])
    # And the text is now searchable through the index (#150).
    assert note["id"] in {r["note_id"] for r in search_index_rows("Teilzahlungsmodell")}


def test_reextract_never_modifies_real_md_attachment(project, note):
    """A real attachment literally named x.pdf.md must never be overwritten by the
    regeneration of x.pdf's sibling (acceptance #1)."""
    att_dir = _get_attachments_dir(note)
    att_dir.mkdir(parents=True, exist_ok=True)
    pdf = att_dir / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4 real pdf bytes")
    real_md = att_dir / "x.pdf.md"
    real_md.write_text("REAL ATTACHMENT — do not touch", encoding="utf-8")
    _seed_legacy_attachments(note["id"], [
        {"name": "x.pdf", "path": str(pdf), "size": pdf.stat().st_size},
        {"name": "x.pdf.md", "path": str(real_md), "size": real_md.stat().st_size},
    ])

    result = reextract_attachments(dry_run=False)

    # The real x.pdf.md file is byte-for-byte untouched...
    assert real_md.read_text(encoding="utf-8") == "REAL ATTACHMENT — do not touch"
    # ...and x.pdf is reported as protected/skipped, never regenerated.
    assert any(r["name"] == "x.pdf" for r in result["skipped"])
    assert not any(r["name"] == "x.pdf" for r in result["regenerated"])
    # x.pdf keeps no fabricated status (its sibling slot is a real file).
    x_entry = next(a for a in _att_entries(note["id"]) if a["name"] == "x.pdf")
    assert "text_status" not in x_entry


def test_reextract_idempotent(project, note):
    att_dir = _get_attachments_dir(note)
    att_dir.mkdir(parents=True, exist_ok=True)
    md = att_dir / "readme.md"
    md.write_text("idempotency marker content", encoding="utf-8")
    _seed_legacy_attachments(note["id"], [{"name": "readme.md", "path": str(md), "size": md.stat().st_size}])

    first = reextract_attachments(dry_run=False)
    assert any(r["name"] == "readme.md" for r in first["regenerated"])
    entry = next(a for a in _att_entries(note["id"]) if a["name"] == "readme.md")
    assert entry["text_status"] == "extracted"
    assert entry["text_path"] == str(md)  # .md: the file itself is the text
    snapshot = _att_entries(note["id"])

    second = reextract_attachments(dry_run=False)
    assert second["regenerated"] == []  # already has a status → not touched again
    assert _att_entries(note["id"]) == snapshot


def test_reextract_removes_stale_md_md_sibling(project, note):
    att_dir = _get_attachments_dir(note)
    att_dir.mkdir(parents=True, exist_ok=True)
    md = att_dir / "guide.md"
    md.write_text("the real guide text", encoding="utf-8")
    stale = att_dir / "guide.md.md"  # pointless pre-#148 generated sibling
    stale.write_text("stale markitdown conversion of a markdown file", encoding="utf-8")
    _seed_legacy_attachments(note["id"], [{"name": "guide.md", "path": str(md), "size": md.stat().st_size}])

    reextract_attachments(dry_run=False)

    assert not stale.exists()           # cleaned up
    assert md.read_text(encoding="utf-8") == "the real guide text"  # original untouched


def test_reextract_missing_original_reported(project, note):
    _seed_legacy_attachments(note["id"], [
        {"name": "gone.pdf", "path": str(_get_attachments_dir(note) / "gone.pdf"), "size": 10},
    ])
    before = _att_entries(note["id"])

    result = reextract_attachments(dry_run=False)

    assert any(r["name"] == "gone.pdf" for r in result["failed"])
    assert _att_entries(note["id"]) == before  # nothing changed, no exception


def test_reextract_skips_entries_that_already_have_status(project, note, tmp_path):
    # A normally-attached file already carries a settled #149 status (here: extracted).
    src = tmp_path / "settled.md"
    src.write_text("settled text", encoding="utf-8")
    attach_file(note["id"], str(src), home_override=_HOME)
    assert _att_entries(note["id"])[0]["text_status"] == "extracted"
    before = _att_entries(note["id"])

    result = reextract_attachments(dry_run=False)

    assert result["regenerated"] == []
    assert result["skipped"] == []
    assert _att_entries(note["id"]) == before


def test_reextract_scoped_to_project(tmp_path, monkeypatch):
    monkeypatch.setattr("tools.projects.get_docs_root", lambda: tmp_path)
    p1 = create_project("Re One")
    p2 = create_project("Re Two")
    n1 = add_note(p1["id"], "N1", "c1")
    n2 = add_note(p2["id"], "N2", "c2")
    for n in (n1, n2):
        att_dir = _get_attachments_dir(n)
        att_dir.mkdir(parents=True, exist_ok=True)
        f = att_dir / "doc.md"
        f.write_text("content", encoding="utf-8")
        _seed_legacy_attachments(n["id"], [{"name": "doc.md", "path": str(f), "size": f.stat().st_size}])

    result = reextract_attachments(dry_run=False, project_id=p1["id"])

    assert {r["note_id"] for r in result["regenerated"]} == {n1["id"]}
    # p2's legacy entry is untouched.
    assert "text_status" not in _att_entries(n2["id"])[0]


def test_reextract_entry_without_path_is_reported_not_raised(project, note, tmp_path, monkeypatch):
    other = add_note(project["id"], "Other", "c")
    att_dir = _get_attachments_dir(other)
    att_dir.mkdir(parents=True, exist_ok=True)
    good = att_dir / "good.md"
    good.write_text("good text", encoding="utf-8")
    _seed_legacy_attachments(note["id"], [{"name": "broken", "size": 1}, {"name": "empty", "path": ""}])
    _seed_legacy_attachments(other["id"], [{"name": "good.md", "path": str(good), "size": 9}])

    result = reextract_attachments(dry_run=False)

    assert {r["name"] for r in result["failed"]} == {"broken", "empty"}
    # The malformed entries did not abort the sweep: the other note was still repaired.
    assert [r["name"] for r in result["regenerated"]] == ["good.md"]


def test_reextract_retries_failed_entry(project, note):
    """An extraction that failed earlier (e.g. converter unavailable) is retried."""
    att_dir = _get_attachments_dir(note)
    att_dir.mkdir(parents=True, exist_ok=True)
    md = att_dir / "later.md"
    md.write_text("readable now", encoding="utf-8")
    _seed_legacy_attachments(note["id"], [{
        "name": "later.md", "path": str(md), "size": md.stat().st_size,
        "sha256": "0" * 64, "text_status": "failed", "text_path": None,
    }])

    result = reextract_attachments(dry_run=False)

    assert [(r["name"], r["text_status"]) for r in result["regenerated"]] == [("later.md", "extracted")]
    entry = _att_entries(note["id"])[0]
    assert entry["text_status"] == "extracted"
    assert entry["text_path"] == str(md)


def test_reextract_failed_entry_never_touches_occupied_slot(project, note):
    """A failed entry generated no sibling, so a file in its slot belongs to someone else."""
    att_dir = _get_attachments_dir(note)
    att_dir.mkdir(parents=True, exist_ok=True)
    pdf = att_dir / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 bytes")
    occupant = att_dir / "scan.pdf.md"
    occupant.write_text("hand-made notes, not generated", encoding="utf-8")
    _seed_legacy_attachments(note["id"], [{
        "name": "scan.pdf", "path": str(pdf), "size": pdf.stat().st_size,
        "sha256": "0" * 64, "text_status": "failed", "text_path": None,
    }])
    before = _att_entries(note["id"])

    result = reextract_attachments(dry_run=False)

    assert occupant.read_text(encoding="utf-8") == "hand-made notes, not generated"
    assert [r["name"] for r in result["skipped"]] == ["scan.pdf"]
    assert result["regenerated"] == []
    assert _att_entries(note["id"]) == before
