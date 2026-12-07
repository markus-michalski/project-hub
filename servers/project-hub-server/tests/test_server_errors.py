"""Tool error reasons reach the model (project-hub#165).

MCPServer passes only a ToolError's message to the client; any other exception is a
crash and the model sees nothing but "Error executing tool <name>". The tools raise
ValueError/OSError on purpose with reasons the skills act on, so server.py turns those
two into ToolError. Every other exception type stays hidden.
"""
import asyncio
import re
from pathlib import Path

import pytest
import server
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from server import mcp

SERVER_PY = Path(server.__file__)


def _call(name: str, arguments: dict):
    return asyncio.run(mcp.call_tool(name, arguments))


def test_value_error_reason_reaches_the_client():
    with pytest.raises(ToolError) as excinfo:
        _call("tool_remove_attachment", {"note_id": 99999, "file_name": "x.pdf", "confirm": True})

    assert not isinstance(excinfo.value, UnexpectedToolError)
    assert "Note not found: 99999" in str(excinfo.value)


def test_os_error_reason_reaches_the_client(monkeypatch):
    def failing_get_session():
        raise PermissionError("simulated: config directory is not readable")

    monkeypatch.setattr(server, "get_session", failing_get_session)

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

    monkeypatch.setattr(server, "get_session", crashing_get_session)

    with pytest.raises(UnexpectedToolError) as excinfo:
        _call("tool_get_session", {})

    assert "internal detail" not in str(excinfo.value)


def test_every_registered_tool_goes_through_the_error_wrapper():
    unwrapped = [
        tool.name
        for tool in mcp._tool_manager.list_tools()
        if not getattr(tool.fn, "__project_hub_tool__", False)
    ]
    assert unwrapped == []


def test_server_registers_no_tool_with_the_bare_decorator():
    source = SERVER_PY.read_text(encoding="utf-8")
    assert re.search(r"^@mcp\.tool\(", source, re.MULTILINE) is None
