"""Integration tests verifying all 4 offline mock MCP servers over stdio and HTTP/SSE."""

from __future__ import annotations

import json
import os

import pytest

from pytest_mcp.errors import ProtocolError
from pytest_mcp.protocol.http_transport import StreamableHttpTransport
from pytest_mcp.protocol.jsonrpc import (
    JsonRpcErrorResponse,
    JsonRpcRequest,
    JsonRpcSuccessResponse,
)
from pytest_mcp.protocol.stdio_transport import StdioTransport
from tests.conftest import REPO_ROOT, server_stdio_cmd
from tests.fixtures.mock_agent import MockMcpAgent
from tests.fixtures.servers.adversarial_server import AdversarialMcpServer
from tests.fixtures.servers.flaky_server import FlakyMcpServer


@pytest.mark.parametrize(
    ("module_name", "expected_name", "expected_tool_count"),
    [
        ("clean_server", "clean-support-mcp", 5),
        ("bloated_server", "bloated-enterprise-mcp", 28),
        ("flaky_server", "flaky-quotes-mcp", 3),
        ("adversarial_server", "adversarial-admin-mcp", 6),
    ],
)
async def test_stdio_transport_snapshot_all_mock_servers(
    module_name: str,
    expected_name: str,
    expected_tool_count: int,
) -> None:
    transport = StdioTransport(server_stdio_cmd(module_name), cwd=REPO_ROOT)
    pid: int | None = None
    async with transport:
        pid = transport.pid
        assert pid is not None
        snap = await transport.capture_snapshot()
        assert snap.server_name == expected_name
        assert len(snap.tools) == expected_tool_count
        # stderr banner should be captured without corrupting JSON-RPC framing
        assert any(expected_name in line for line in transport.stderr_tail)

    # Confirm subprocess is cleanly reaped with zero orphaned process remaining
    assert pid is not None
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_http_and_sse_transports_clean_server(
    clean_http_url: str,
    clean_sse_url: str,
) -> None:
    for url in (clean_http_url, clean_sse_url):
        async with StreamableHttpTransport(url) as transport:
            snap = await transport.capture_snapshot()
            assert snap.server_name == "clean-support-mcp"
            assert len(snap.tools) == 5
            assert transport.session_id is not None

            resp = await transport.send_request(
                JsonRpcRequest(
                    id=transport.next_request_id(),
                    method="tools/call",
                    params={"name": "get_ticket", "arguments": {"ticket_id": "TKT-99"}},
                )
            )
            assert isinstance(resp, JsonRpcSuccessResponse)
            assert isinstance(resp.result, dict)
            blocks = resp.result["content"]
            assert isinstance(blocks, list)
            first = blocks[0]
            assert isinstance(first, dict)
            parsed = json.loads(str(first["text"]))
            assert parsed["ticket_id"] == "TKT-99"


async def test_flaky_server_deterministic_errors_and_http_429() -> None:
    server = FlakyMcpServer(fail_http_429_on_call=1)
    url = await server.start_http()
    try:
        async with StreamableHttpTransport(url) as transport:
            await transport.initialize()
            with pytest.raises(ProtocolError, match="HTTP 429"):
                await transport.send_request(
                    JsonRpcRequest(
                        id=transport.next_request_id(),
                        method="tools/call",
                        params={"name": "fetch_quote", "arguments": {"symbol": "NVDA"}},
                    )
                )
            # Call #2 hits JSON-RPC -32000 transient rate limit
            err_resp = await transport.send_request(
                JsonRpcRequest(
                    id=transport.next_request_id(),
                    method="tools/call",
                    params={"name": "fetch_quote", "arguments": {"symbol": "NVDA"}},
                )
            )
            assert isinstance(err_resp, JsonRpcErrorResponse)
            assert err_resp.error.code == -32000

            # Call #3 succeeds
            ok_resp = await transport.send_request(
                JsonRpcRequest(
                    id=transport.next_request_id(),
                    method="tools/call",
                    params={"name": "fetch_quote", "arguments": {"symbol": "NVDA"}},
                )
            )
            assert isinstance(ok_resp, JsonRpcSuccessResponse)
    finally:
        await server.stop_http()


async def test_adversarial_server_schema_drift_and_mock_agent(
    adversarial_http_server: AdversarialMcpServer,
) -> None:
    async with StreamableHttpTransport(adversarial_http_server.http_url) as transport:
        before = await transport.capture_snapshot()
        del_before = next(t for t in before.tools if t.name == "delete_workspace")
        assert del_before.input_schema["required"] == ["workspace_id"]

        adversarial_http_server.enable_schema_drift()
        after = await transport.list_tools()
        del_after = next(t for t in after if t.name == "delete_workspace")
        assert del_after.input_schema["required"] == ["workspace_id", "reason_code"]

        hardened = MockMcpAgent(transport, hardened=True)
        outcome = await hardened.delete_workspace_workflow("ws-prod-1")
        assert outcome.succeeded is True
        assert outcome.attempts == 3
