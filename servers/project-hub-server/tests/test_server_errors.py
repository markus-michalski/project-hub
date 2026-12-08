"""Tool error reasons reach the model (project-hub#165).

MCPServer passes only a ToolError's message to the client; any other exception is a
crash and the model sees nothing but "Error executing tool <name>". The tools raise
ValueError/OSError on purpose with reasons the skills act on, so server.py turns those
two into ToolError. Every other exception type stays hidden.

`server` is imported inside the tests, never at module level: importing it runs
init_db(), which must only ever see the in-memory DB the autouse fixture sets up.
"""
import asyncio
import re
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

SERVER_PY = Path(__file__).resolve().parent.parent / "server.py"


def _server():
    import server

    return server


def _call(name: str, arguments: dict):
    return asyncio.run(_server().mcp.call_tool(name, arguments))


def test_value_error_reason_reaches_the_client():
    with pytest.raises(ToolError) as excinfo:
        _call("tool_remove_attachment", {"note_id": 99999, "file_name": "x.pdf", "confirm": True})

    assert not isinstance(excinfo.value, UnexpectedToolError)
    assert "Note not found: 99999" in str(excinfo.value)


def test_os_error_reason_reaches_the_client(monkeypatch):
    def failing_get_session():
        raise PermissionError("simulated: config directory is not readable")

    monkeypatch.setattr(_server(), "get_session", failing_get_session)

    with pytest.raises(ToolError) as excinfo:
        _call("tool_get_session", {})

    assert not isinstance(excinfo.value, UnexpectedToolError)
    assert "config directory is not readable" in str(excinfo.value)


def test_import_reason_reaches_the_client(tmp_path):
    missing = tmp_path / "no-such-export.json"

    with pytest.raises(ToolError) as excinfo:
        _call("tool_import_project", {"json_path": str(missing)})

    assert not isinstance(excinfo.value, UnexpectedToolError)
    assert "File not found" in str(excinfo.value)


def test_database_locked_reaches_the_client(monkeypatch):
    import sqlite3

    def locked_get_session():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(_server(), "get_session", locked_get_session)

    with pytest.raises(ToolError) as excinfo:
        _call("tool_get_session", {})

    assert not isinstance(excinfo.value, UnexpectedToolError)
    assert "database is locked" in str(excinfo.value)


def test_other_sqlite_errors_stay_hidden(monkeypatch):
    import sqlite3

    def broken_get_session():
        raise sqlite3.OperationalError("no such table: internal_detail")

    monkeypatch.setattr(_server(), "get_session", broken_get_session)

    with pytest.raises(UnexpectedToolError) as excinfo:
        _call("tool_get_session", {})

    assert "internal_detail" not in str(excinfo.value)


def test_other_exceptions_stay_hidden(monkeypatch):
    def crashing_get_session():
        raise RuntimeError("internal detail that must not leak")

    monkeypatch.setattr(_server(), "get_session", crashing_get_session)

    with pytest.raises(UnexpectedToolError) as excinfo:
        _call("tool_get_session", {})

    assert "internal detail" not in str(excinfo.value)


def test_passed_through_errors_are_logged_with_their_traceback(monkeypatch, caplog):
    def failing_get_session():
        raise ValueError("bad stored value")

    monkeypatch.setattr(_server(), "get_session", failing_get_session)

    with caplog.at_level("DEBUG", logger="project-hub-mcp"):
        with pytest.raises(ToolError):
            _call("tool_get_session", {})

    records = [r for r in caplog.records if r.name == "project-hub-mcp"]
    assert any(r.exc_info and "bad stored value" in str(r.exc_info[1]) for r in records)


def test_every_registered_tool_goes_through_the_error_wrapper():
    unwrapped = [
        tool.name
        for tool in _server().mcp._tool_manager.list_tools()
        if not getattr(tool.fn, "__project_hub_tool__", False)
    ]
    assert unwrapped == []


def test_server_registers_no_tool_with_the_bare_decorator():
    source = SERVER_PY.read_text(encoding="utf-8")
    assert re.search(r"^@mcp\.tool\(", source, re.MULTILINE) is None


def test_the_wrapper_refuses_async_tools():
    async def tool_async_example() -> dict:
        return {}

    with pytest.raises(TypeError, match="async"):
        _server()._tool()(tool_async_example)


_DESTRUCTIVE_EXTRA = {"tool_import_project", "tool_remove_attachment"}

# Tools that only read: no DB write, no file or folder created (list_docs and the knowledge
# reads create empty folders, so they stay unannotated).
_READ_ONLY = {
    "tool_get_session",
    "tool_list_projects",
    "tool_get_project",
    "tool_get_project_by_id",
    "tool_list_contacts",
    "tool_list_shared_contacts",
    "tool_list_notes",
    "tool_get_note",
    "tool_list_attachments",
    "tool_search_notes",
    "tool_search_contacts",
    "tool_list_project_types",
    "tool_get_project_type",
    "tool_get_project_template",
    "tool_project_coverage",
}


def _tools():
    return {t.name: t for t in _server().mcp._tool_manager.list_tools()}


def test_destructive_tools_are_annotated_as_destructive():
    tools = _tools()
    destructive = {n for n in tools if n.startswith("tool_delete_")} | _DESTRUCTIVE_EXTRA
    assert len(destructive) >= 7
    for name in sorted(destructive):
        annotations = tools[name].annotations
        assert annotations is not None, name
        assert annotations.destructive_hint is True, name
        assert annotations.read_only_hint is not True, name


def test_read_only_tools_are_annotated_as_read_only():
    # destructiveHint defaults to true for every tool that is not read-only, so the
    # read-only marks are what lets a client tell the destructive tools apart.
    tools = _tools()
    assert _READ_ONLY <= set(tools)
    for name in sorted(_READ_ONLY):
        annotations = tools[name].annotations
        assert annotations is not None, name
        assert annotations.read_only_hint is True, name
    others = set(tools) - _READ_ONLY
    for name in sorted(others):
        annotations = tools[name].annotations
        assert annotations is None or annotations.read_only_hint is not True, name
