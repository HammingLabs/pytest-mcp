"""Unit tests for JSON-RPC 2.0 parsing, MCP types, SSE parsing, and snapshot loading."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pytest_mcp.errors import ProtocolError
from pytest_mcp.protocol.http_transport import load_snapshot_file, parse_sse_jsonrpc_messages
from pytest_mcp.protocol.jsonrpc import (
    JsonRpcErrorObject,
    JsonRpcErrorResponse,
    JsonRpcNotification,
    JsonRpcRequest,
    JsonRpcSuccessResponse,
    canonical_json_dumps,
    parse_jsonrpc_message,
    serialize_jsonrpc_message,
)
from pytest_mcp.protocol.mcp_types import (
    McpInitializeResult,
    McpToolCallResult,
    McpToolDefinition,
)


def test_parse_and_serialize_request_roundtrip() -> None:
    req = JsonRpcRequest(id=1, method="tools/list", params={"cursor": "abc"})
    wire = serialize_jsonrpc_message(req)
    parsed = parse_jsonrpc_message(wire)
    assert parsed == req


def test_parse_and_serialize_notification_roundtrip() -> None:
    notif = JsonRpcNotification(method="notifications/initialized")
    wire = serialize_jsonrpc_message(notif)
    parsed = parse_jsonrpc_message(wire)
    assert parsed == notif


def test_parse_and_serialize_success_and_error_responses() -> None:
    ok = JsonRpcSuccessResponse(id="req-9", result={"tools": []})
    assert parse_jsonrpc_message(serialize_jsonrpc_message(ok)) == ok

    err = JsonRpcErrorResponse(
        id=42,
        error=JsonRpcErrorObject(code=-32000, message="Rate limited", data={"retry": 1}),
    )
    assert parse_jsonrpc_message(serialize_jsonrpc_message(err)) == err


@pytest.mark.parametrize(
    "raw",
    [
        "{not valid json",
        "[]",
        '{"jsonrpc": "1.0", "method": "ping"}',
        '{"jsonrpc": "2.0", "id": true, "method": "ping"}',
        '{"jsonrpc": "2.0", "id": 1, "result": {}, "error": {"code": -1, "message": "both"}}',
        '{"jsonrpc": "2.0", "id": 1}',
        '{"jsonrpc": "2.0", "id": 1, "error": {"code": "bad", "message": "x"}}',
    ],
)
def test_parse_jsonrpc_rejects_malformed_frames(raw: str) -> None:
    with pytest.raises(ProtocolError):
        parse_jsonrpc_message(raw)


def test_canonical_json_dumps_sorts_keys_deterministically() -> None:
    a = canonical_json_dumps({"b": 1, "a": {"z": True, "m": [2, 1]}})
    b = canonical_json_dumps({"a": {"m": [2, 1], "z": True}, "b": 1})
    assert a == b
    assert a == '{"a":{"m":[2,1],"z":true},"b":1}'


def test_parse_sse_jsonrpc_messages() -> None:
    sse = (
        "event: message\n"
        'data: {"jsonrpc":"2.0","id":1,"result":{"tools":[]}}\n\n'
        ": keepalive comment\n"
        "event: message\n"
        'data: {"jsonrpc":"2.0","method":"notifications/progress","params":{"progress":1}}\n\n'
    )
    msgs = parse_sse_jsonrpc_messages(sse)
    assert len(msgs) == 1
    assert isinstance(msgs[0], JsonRpcSuccessResponse)
    assert msgs[0].id == 1


def test_mcp_types_parsing_and_snapshot_loader(tmp_path: Path) -> None:
    init = McpInitializeResult.from_json(
        {
            "protocolVersion": "2025-03-26",
            "serverInfo": {"name": "demo", "version": "1.2.3"},
            "capabilities": {"tools": {}},
        }
    )
    assert init.server_info.name == "demo"
    assert init.protocol_version == "2025-03-26"

    tool = McpToolDefinition.from_json(
        {
            "name": "ping_tool",
            "description": "Ping.",
            "inputSchema": {"type": "object", "properties": {}},
        }
    )
    assert tool.to_dict()["name"] == "ping_tool"

    call_res = McpToolCallResult.from_json(
        {"content": [{"type": "text", "text": "pong"}], "isError": False}
    )
    assert call_res.content[0].text == "pong"
    assert call_res.is_error is False

    snap_file = tmp_path / "snapshot.json"
    snap_file.write_text(
        json.dumps({"server": {"name": "offline-demo"}, "tools": [tool.to_dict()]}),
        encoding="utf-8",
    )
    snaps = load_snapshot_file(snap_file)
    assert len(snaps) == 1
    snap = snaps[0]
    assert snap.server_name == "offline-demo"
    assert len(snap.tools) == 1
    assert snap.tools[0].name == "ping_tool"
