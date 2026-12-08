"""Tests for custom project type management."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from tools.project_types import (
    create_project_from_template,
    create_project_type,
    delete_project_type,
    get_project_template,
    get_project_type,
    list_project_types,
)


@pytest.fixture()
def type_dirs(tmp_path, monkeypatch):
    """Provide isolated built-in and user project-type directories."""
    builtin = tmp_path / "builtin-types"
    user = tmp_path / "user-types"
    builtin.mkdir()
    user.mkdir()

    monkeypatch.setattr("tools.project_types._BUILTIN_TYPES_ROOT", builtin)
    monkeypatch.setattr("tools.project_types._get_user_types_root", lambda: user)

    return builtin, user


def _make_type(parent: Path, name: str, label: str = "", description: str = "") -> Path:
    d = parent / name
    d.mkdir(parents=True)
    readme = f"""---
name: {name}
label: {label or name}
description: {description}
---

# {label or name}
"""
    (d / "README.md").write_text(readme, encoding="utf-8")
    return d


# ---------------------------------------------------------------------------
# list_project_types
# ---------------------------------------------------------------------------

def test_list_returns_builtins(type_dirs):
    builtin, _ = type_dirs
    _make_type(builtin, "it-project", "IT Project", "Internal IT project")

    result = list_project_types()

    assert len(result) == 1
    assert result[0]["name"] == "it-project"
    assert result[0]["source"] == "built-in"


def test_list_returns_custom(type_dirs):
    _, user = type_dirs
    _make_type(user, "hr-onboarding", "HR Onboarding", "Human resources onboarding")

    result = list_project_types()

    assert len(result) == 1
    assert result[0]["name"] == "hr-onboarding"
    assert result[0]["source"] == "custom"


def test_list_returns_both_with_source_indicator(type_dirs):
    builtin, user = type_dirs
    _make_type(builtin, "it-project", "IT Project")
    _make_type(user, "hr-onboarding", "HR Onboarding")

    result = list_project_types()
    sources = {r["name"]: r["source"] for r in result}

    assert sources["it-project"] == "built-in"
    assert sources["hr-onboarding"] == "custom"


def test_list_custom_overrides_builtin(type_dirs):
    builtin, user = type_dirs
    _make_type(builtin, "generic", "Generic (built-in)")
    _make_type(user, "generic", "Generic (custom)")

    result = list_project_types()
    generic = next(r for r in result if r["name"] == "generic")

    assert generic["source"] == "custom"
    assert len(result) == 1


def test_list_empty_when_no_types(type_dirs):
    result = list_project_types()
    assert result == []


# ---------------------------------------------------------------------------
# get_project_type
# ---------------------------------------------------------------------------

def test_get_builtin_type(type_dirs):
    builtin, _ = type_dirs
    _make_type(builtin, "consulting", "Consulting", "Client consulting project")

    result = get_project_type("consulting")

    assert result is not None
    assert result["name"] == "consulting"
    assert result["source"] == "built-in"
    assert "readme" in result
    assert result["readme"] != ""


def test_get_custom_type(type_dirs):
    _, user = type_dirs
    _make_type(user, "real-estate", "Real Estate", "Property management")

    result = get_project_type("real-estate")

    assert result is not None
    assert result["source"] == "custom"


def test_get_custom_takes_precedence_over_builtin(type_dirs):
    builtin, user = type_dirs
    _make_type(builtin, "generic", "Generic built-in")
    _make_type(user, "generic", "Generic custom")

    result = get_project_type("generic")

    assert result is not None
    assert result["source"] == "custom"


def test_get_nonexistent_returns_none(type_dirs):
    result = get_project_type("does-not-exist")
    assert result is None


# ---------------------------------------------------------------------------
# create_project_type
# ---------------------------------------------------------------------------

def test_create_project_type_basic(type_dirs):
    _, user = type_dirs

    result = create_project_type("Legal", description="Legal case management")

    assert result["name"] == "legal"
    assert result["label"] == "Legal"
    assert result["source"] == "custom"
    assert result["created"] is True
    assert (user / "legal" / "README.md").exists()
    assert (user / "legal" / "knowledge").is_dir()


def test_create_project_type_with_phases(type_dirs):
    _, user = type_dirs

    create_project_type("HR", phases=["Intake", "Onboarding", "Integration"])

    readme = (user / "hr" / "README.md").read_text()
    assert "Intake" in readme
    assert "Onboarding" in readme
    assert "Integration" in readme


def test_create_project_type_with_contacts(type_dirs):
    _, user = type_dirs

    create_project_type("Event", contacts=["Event Manager", "Venue Contact", "Catering"])

    readme = (user / "event" / "README.md").read_text()
    assert "Event Manager" in readme
    assert "Venue Contact" in readme


def test_create_project_type_slugifies_name(type_dirs):
    _, user = type_dirs

    result = create_project_type("Real Estate & Property")

    assert result["name"] == "real-estate-property"
    assert (user / "real-estate-property").exists()


def test_create_project_type_duplicate_returns_error(type_dirs):
    _, user = type_dirs
    create_project_type("Legal")

    result = create_project_type("Legal")

    assert "error" in result


def test_create_project_type_flags_builtin_override(type_dirs):
    builtin, _ = type_dirs
    _make_type(builtin, "generic", "Generic built-in")

    result = create_project_type("generic")

    assert result["overrides_builtin"] is True


# ---------------------------------------------------------------------------
# delete_project_type
# ---------------------------------------------------------------------------

def test_delete_custom_type(type_dirs):
    _, user = type_dirs
    _make_type(user, "my-type", "My Type")

    result = delete_project_type("my-type")

    assert result["deleted"] is True
    assert result["restored_builtin"] is False
    assert not (user / "my-type").exists()


def test_delete_builtin_returns_error(type_dirs):
    builtin, _ = type_dirs
    _make_type(builtin, "it-project", "IT Project")

    result = delete_project_type("it-project")

    assert "error" in result
    assert (builtin / "it-project").exists()


def test_delete_nonexistent_returns_error(type_dirs):
    result = delete_project_type("does-not-exist")
    assert "error" in result


def test_delete_override_removes_custom_and_restores_builtin(type_dirs):
    builtin, user = type_dirs
    _make_type(builtin, "consulting", "Consulting")
    _make_type(user, "consulting", "Consulting")

    result = delete_project_type("consulting")

    assert result["deleted"] is True
    assert result["restored_builtin"] is True
    assert not (user / "consulting").exists()
    assert (builtin / "consulting").exists()


@pytest.mark.parametrize("name", ["", ".", "..", "../sibling", "my-type/..", "My Type", "UPPER"])
def test_delete_rejects_names_that_are_not_type_slugs(type_dirs, name):
    builtin, user = type_dirs
    sibling = user.parent / "sibling"
    sibling.mkdir()
    _make_type(user, "my-type", "My Type")

    result = delete_project_type(name)

    assert "error" in result
    assert sibling.is_dir()
    assert (user / "my-type").is_dir()
    assert user.is_dir()


def test_delete_rejects_absolute_path(type_dirs, tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()

    result = delete_project_type(str(target))

    assert "error" in result
    assert target.is_dir()


def test_delete_plain_file_in_types_folder_is_not_found(type_dirs):
    _, user = type_dirs
    (user / "stray").write_text("not a type", encoding="utf-8")

    result = delete_project_type("stray")

    assert "error" in result
    assert (user / "stray").is_file()


@pytest.mark.parametrize("name", ["", "..", "../sibling", "My Type"])
def test_get_returns_none_for_names_that_are_not_type_slugs(type_dirs, name):
    _, user = type_dirs
    sibling = user.parent / "sibling"
    sibling.mkdir()
    (sibling / "README.md").write_text("---\nname: sibling\n---\n", encoding="utf-8")

    assert get_project_type(name) is None


def test_get_returns_none_for_absolute_path(type_dirs, tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "README.md").write_text("---\nname: elsewhere\n---\n", encoding="utf-8")

    assert get_project_type(str(target)) is None


def test_folder_whose_name_is_not_a_slug_is_neither_read_nor_deleted(type_dirs):
    _, user = type_dirs
    folder = _make_type(user, "My_Type", "My Type")

    assert get_project_type("My_Type") is None
    assert "error" in delete_project_type("My_Type")
    assert folder.is_dir()


def test_linked_type_folder_is_read_and_delete_removes_only_the_link(type_dirs, tmp_path):
    _, user = type_dirs
    target = tmp_path / "outside"
    target.mkdir()
    (target / "README.md").write_text("---\nname: linked\nlabel: Linked\n---\n", encoding="utf-8")
    (target / "template.md").write_text("---\nproject_type: linked\n---\n", encoding="utf-8")
    try:
        (user / "linked").symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("creating symlinks is not allowed here")

    found = get_project_type("linked")
    assert found is not None
    assert found["source"] == "custom"
    assert get_project_template("linked")["template_content"] == "---\nproject_type: linked\n---\n"

    result = delete_project_type("linked")

    assert result["deleted"] is True
    assert not (user / "linked").exists()
    assert not (user / "linked").is_symlink()
    assert (target / "README.md").is_file()
    assert (target / "template.md").is_file()


def test_junction_type_folder_loses_only_the_junction(type_dirs, monkeypatch):
    """A Windows junction is detected from its reparse tag, which every Python version reports."""
    import stat
    import types

    import tools.project_types as pt

    _, user = type_dirs
    junction = user / "joined"
    junction.mkdir()
    (junction / "README.md").write_text("---\nname: joined\n---\n", encoding="utf-8")

    real_lstat = pt._lstat

    def fake_lstat(path):
        if Path(path) == junction:
            return types.SimpleNamespace(st_mode=stat.S_IFDIR, st_reparse_tag=pt._IO_REPARSE_TAG_MOUNT_POINT)
        return real_lstat(path)

    removed: list = []
    monkeypatch.setattr(pt, "_lstat", fake_lstat)
    monkeypatch.setattr(pt.os, "rmdir", lambda p: removed.append(Path(p)))
    monkeypatch.setattr(pt.shutil, "rmtree", lambda *a, **k: pytest.fail("rmtree must not run on a junction"))

    result = delete_project_type("joined")

    assert result["deleted"] is True
    assert removed == [junction]
    assert (junction / "README.md").is_file()


@pytest.mark.skipif(sys.platform != "win32", reason="directory junctions exist only on Windows")
def test_real_junction_type_folder_loses_only_the_junction(type_dirs, tmp_path):
    import _winapi  # type: ignore[import-not-found]

    _, user = type_dirs
    target = tmp_path / "junction-target"
    target.mkdir()
    (target / "README.md").write_text("---\nname: joined\n---\n", encoding="utf-8")
    _winapi.CreateJunction(str(target), str(user / "joined"))

    assert get_project_type("joined") is not None

    result = delete_project_type("joined")

    assert result["deleted"] is True
    assert not os.path.lexists(user / "joined")
    assert (target / "README.md").is_file()


def test_link_to_a_file_is_not_a_type(type_dirs, tmp_path):
    _, user = type_dirs
    target = tmp_path / "some-file.txt"
    target.write_text("data", encoding="utf-8")
    try:
        (user / "file-link").symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("creating symlinks is not allowed here")

    result = delete_project_type("file-link")

    assert "error" in result
    assert (user / "file-link").is_symlink()
    assert target.is_file()


def test_dangling_link_is_not_a_type(type_dirs, tmp_path):
    _, user = type_dirs
    try:
        (user / "gone").symlink_to(tmp_path / "does-not-exist", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("creating symlinks is not allowed here")

    result = delete_project_type("gone")

    assert "error" in result
    assert (user / "gone").is_symlink()


# ---------------------------------------------------------------------------
# get_project_template
# ---------------------------------------------------------------------------

def _write_template(parent: Path, name: str, body: str) -> Path:
    d = parent / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "template.md").write_text(body, encoding="utf-8")
    return d


def test_template_of_custom_type(type_dirs):
    builtin, user = type_dirs
    _write_template(builtin, "generic", "---\nproject_type: generic\n---\n")
    _write_template(user, "my-type", "---\nproject_type: my-type\ncustom: yes\n---\n")

    result = get_project_template("my-type")

    assert result["project_type"] == "my-type"
    assert "custom: yes" in result["template_content"]


@pytest.mark.parametrize("name", ["", "..", "../outside", "My Type"])
def test_template_name_that_is_not_a_slug_gets_the_unchanged_generic_template(type_dirs, name):
    builtin, user = type_dirs
    _write_template(builtin, "generic", "---\nproject_type: generic\n---\n")
    _write_template(user.parent, "outside", "OUTSIDE CONTENT")
    _write_template(user.parent, "", "PARENT CONTENT")

    result = get_project_template(name)

    assert result["project_type"] == "generic"
    assert result.get("fallback") is True
    assert "OUTSIDE CONTENT" not in result["template_content"]
    assert "PARENT CONTENT" not in result["template_content"]
    assert "project_type: generic" in result["template_content"]


def test_template_absolute_path_gets_the_generic_template(type_dirs, tmp_path):
    builtin, _ = type_dirs
    _write_template(builtin, "generic", "---\nproject_type: generic\n---\n")
    target = _write_template(tmp_path, "elsewhere", "ELSEWHERE CONTENT")

    result = get_project_template(str(target))

    assert result.get("fallback") is True
    assert "ELSEWHERE CONTENT" not in result["template_content"]


def test_create_project_from_template_duplicate_name_returns_structured_error(tmp_path, monkeypatch):
    monkeypatch.setattr("tools.projects.get_docs_root", lambda: tmp_path)
    template = "---\nname: Dup Template Project\n---\n"

    create_project_from_template(template_content=template)
    result = create_project_from_template(template_content=template)

    assert "error" in result


# ---------------------------------------------------------------------------
# MCP response wrapping contract (see CLAUDE.md "Response wrapping")
#
# MCPServer wraps a tool's return value in {"result": ...} for any return
# annotation other than a plain `dict` (list[dict], dict | None, bool, ...).
# skills/configure/SKILL.md hard-codes this per-tool for the three
# project-type tools it calls: tool_list_project_types and
# tool_get_project_type ARE wrapped, tool_delete_project_type is NOT
# (it is declared `-> dict`). These tests pin that contract at the
# `def tool_*(...) -> ...` annotation level so a signature change that
# would silently break the skill's guidance fails CI instead.
# ---------------------------------------------------------------------------

def _output_schema(tool_name: str):
    from server import mcp

    tool = mcp._tool_manager.get_tool(tool_name)
    assert tool is not None, f"tool {tool_name!r} is not registered on the MCP server"
    return tool.output_schema


def test_list_project_types_tool_is_wrapped():
    assert _output_schema("tool_list_project_types") is not None


def test_get_project_type_tool_is_wrapped():
    assert _output_schema("tool_get_project_type") is not None


def test_delete_project_type_tool_is_not_wrapped():
    assert _output_schema("tool_delete_project_type") is None
