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


@pytest.mark.parametrize(
    "name",
    ["tool_delete_project", "tool_import_project", "tool_remove_attachment", "tool_delete_note"],
)
def test_destructive_tools_are_annotated_as_destructive(name):
    tool = next(t for t in _server().mcp._tool_manager.list_tools() if t.name == name)
    assert tool.annotations is not None
    assert tool.annotations.destructive_hint is True
