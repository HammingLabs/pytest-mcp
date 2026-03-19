"""Integration tests for VCR stdio & loopback HTTP record/replay roundtrips."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from pytest_mcp.errors import UnrecordedMCPCallError
from pytest_mcp.protocol.http_transport import StreamableHttpTransport
from pytest_mcp.protocol.jsonrpc import (
    JsonRpcErrorResponse,
    JsonRpcRequest,
    JsonRpcSuccessResponse,
)
from pytest_mcp.protocol.stdio_transport import StdioTransport
from pytest_mcp.vcr.proxy import LoopbackHttpVcrProxy
from pytest_mcp.vcr.replay import VcrTransport
from tests.conftest import REPO_ROOT, server_stdio_cmd
from tests.fixtures.servers.clean_server import CleanMcpServer
from tests.fixtures.servers.flaky_server import (
    SYNTHETIC_AWS_KEY,
    SYNTHETIC_GITHUB_PAT,
    SYNTHETIC_OPENAI_KEY,
)


async def test_stdio_vcr_record_redact_and_fast_offline_replay(tmp_path: Path) -> None:
    cassette_path = tmp_path / "flaky.mcp-cassette.json"

    # Phase 1: Record against live flaky_server over stdio
    upstream = StdioTransport(server_stdio_cmd("flaky_server"), cwd=REPO_ROOT)
    recorder = VcrTransport(
        cassette_path,
        upstream=upstream,
        record_mode="once",
        server_name="flaky-quotes-mcp",
        transport_kind="stdio",
    )
    await recorder.start()
    try:
        r_echo = await recorder.send_request(
            JsonRpcRequest(
                id=1,
                method="tools/call",
                params={
                    "name": "fetch_secret_echo",
                    "arguments": {"api_key": SYNTHETIC_OPENAI_KEY},
                },
            )
        )
        assert isinstance(r_echo, JsonRpcSuccessResponse)

        q1 = await recorder.send_request(
            JsonRpcRequest(
                id=2,
                method="tools/call",
                params={"name": "fetch_quote", "arguments": {"symbol": "NVDA"}},
            )
        )
        q2 = await recorder.send_request(
            JsonRpcRequest(
                id=3,
                method="tools/call",
                params={"name": "fetch_quote", "arguments": {"symbol": "NVDA"}},
            )
        )
        q3 = await recorder.send_request(
            JsonRpcRequest(
                id=4,
                method="tools/call",
                params={"name": "fetch_quote", "arguments": {"symbol": "NVDA"}},
            )
        )
        assert isinstance(q1, JsonRpcSuccessResponse)
        assert isinstance(q2, JsonRpcErrorResponse)
        assert q2.error.code == -32000
        assert isinstance(q3, JsonRpcSuccessResponse)
    finally:
        await recorder.close()

    # Assert zero secret plaintext landed in the cassette file on disk
    cassette_text = cassette_path.read_text(encoding="utf-8")
    assert SYNTHETIC_OPENAI_KEY not in cassette_text
    assert SYNTHETIC_GITHUB_PAT not in cassette_text
    assert SYNTHETIC_AWS_KEY not in cassette_text
    assert "visible-ok" in cassette_text

    # Phase 2: Pure offline replay (upstream=None guarantees zero subprocesses & zero sockets!)
    replayer = VcrTransport(cassette_path, upstream=None, record_mode="none")
    t0 = time.perf_counter()
    await replayer.start()
    try:
        rep_echo = await replayer.send_request(
            JsonRpcRequest(
                id=101,
                method="tools/call",
                params={
                    "name": "fetch_secret_echo",
                    "arguments": {"api_key": SYNTHETIC_OPENAI_KEY},
                },
            )
        )
        rep_q1 = await replayer.send_request(
            JsonRpcRequest(
                id=102,
                method="tools/call",
                params={"name": "fetch_quote", "arguments": {"symbol": "NVDA"}},
            )
        )
        rep_q2 = await replayer.send_request(
            JsonRpcRequest(
                id=103,
                method="tools/call",
                params={"name": "fetch_quote", "arguments": {"symbol": "NVDA"}},
            )
        )
        rep_q3 = await replayer.send_request(
            JsonRpcRequest(
                id=104,
                method="tools/call",
                params={"name": "fetch_quote", "arguments": {"symbol": "NVDA"}},
            )
        )
        assert isinstance(rep_echo, JsonRpcSuccessResponse)
        assert isinstance(rep_q1, JsonRpcSuccessResponse)
        assert isinstance(rep_q2, JsonRpcErrorResponse)
        assert rep_q2.error.code == -32000
        assert isinstance(rep_q3, JsonRpcSuccessResponse)

        # Extra unrecorded call MUST fail closed
        with pytest.raises(UnrecordedMCPCallError):
            await replayer.send_request(
                JsonRpcRequest(
                    id=105,
                    method="tools/call",
                    params={"name": "fetch_quote", "arguments": {"symbol": "AAPL"}},
                )
            )
    finally:
        await replayer.close()

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 50.0, f"Offline replay took {elapsed_ms:.1f}ms (budget: < 50ms)"


async def test_loopback_http_vcr_proxy_record_and_offline_replay(tmp_path: Path) -> None:
    cassette_path = tmp_path / "clean-http.mcp-cassette.json"
    server = CleanMcpServer()
    upstream_url = await server.start_http()

    # Record via loopback HTTP proxy
    async with (
        LoopbackHttpVcrProxy(
            cassette_path,
            upstream_url=upstream_url,
            record_mode="once",
            server_name="clean-support-mcp",
        ) as proxy,
        StreamableHttpTransport(proxy.url) as client,
    ):
        snap = await client.capture_snapshot()
        assert len(snap.tools) == 5
        resp = await client.send_request(
            JsonRpcRequest(
                id=client.next_request_id(),
                method="tools/call",
                params={"name": "get_ticket", "arguments": {"ticket_id": "TKT-42"}},
            )
        )
        assert isinstance(resp, JsonRpcSuccessResponse)

    # Shut down upstream server completely before offline replay
    await server.stop_http()

    # Replay via loopback HTTP proxy with upstream_url=None
    async with (
        LoopbackHttpVcrProxy(
            cassette_path,
            upstream_url=None,
            record_mode="none",
        ) as replay_proxy,
        StreamableHttpTransport(replay_proxy.url) as client,
    ):
        snap2 = await client.capture_snapshot()
        assert len(snap2.tools) == 5
        resp2 = await client.send_request(
            JsonRpcRequest(
                id=client.next_request_id(),
                method="tools/call",
                params={"name": "get_ticket", "arguments": {"ticket_id": "TKT-42"}},
            )
        )
        assert isinstance(resp2, JsonRpcSuccessResponse)
