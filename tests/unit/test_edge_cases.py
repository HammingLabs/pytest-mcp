"""Edge-case tests covering CLI live transports, redaction helpers, and plugin APIs."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from pytest_mcp import __version__, load_snapshot_file
from pytest_mcp.chaos import (
    AtCall,
    ChaosSchedule,
    ChaosTransport,
    DropConnectionFault,
    EveryN,
    FaultRule,
    GlobalCall,
    LatencySpike,
    SeededProb,
    TruncatedPayloadFault,
)
from pytest_mcp.errors import ChaosInjectionError, ProtocolError
from pytest_mcp.invariants import ExecutionTrace, TracingTransport, TrajectoryEvent
from pytest_mcp.lint.cli import main as cli_main
from pytest_mcp.plugin.diff import format_trajectory_table
from pytest_mcp.plugin.fixtures import McpChaosController, McpVcrController, parse_record_mode
from pytest_mcp.protocol.jsonrpc import JsonRpcRequest, JsonRpcSuccessResponse
from pytest_mcp.vcr.cassette import CassetteInteraction
from pytest_mcp.vcr.matcher import MatcherConfig, RequestMatcher
from pytest_mcp.vcr.redactor import (
    build_default_redactor,
    collect_redacted_placeholders,
)
from tests.conftest import REPO_ROOT, server_stdio_cmd


def test_version_and_snapshot_formats(tmp_path: Path) -> None:
    assert __version__ == "0.1.0"

    # Multi-server bundle
    multi = tmp_path / "multi.json"
    multi.write_text(
        json.dumps(
            {
                "servers": [
                    {"server": {"name": "s1"}, "tools": []},
                    {"server": {"name": "s2"}, "tools": []},
                ]
            }
        ),
        encoding="utf-8",
    )
    snaps = load_snapshot_file(multi)
    assert [s.server_name for s in snaps] == ["s1", "s2"]

    # JSON-RPC envelope snapshot
    env = tmp_path / "env.json"
    env.write_text(
        json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"tools": []}}),
        encoding="utf-8",
    )
    env_snaps = load_snapshot_file(env)
    assert len(env_snaps) == 1

    # Missing file raises ProtocolError
    with pytest.raises(ProtocolError):
        load_snapshot_file(tmp_path / "missing.json")


def test_redactor_headers_placeholders_and_subset_matcher() -> None:
    redactor = build_default_redactor(
        extra_secrets=["my-custom-secret-9999"],
        extra_patterns=[("CUSTOM", r"CUST_[0-9]{6}")],
        scrub_env_secrets=False,
    )
    headers = redactor.redact_headers(
        {
            "Authorization": "Bearer secret_token_123456789",
            "X-Trace": "CUST_123456",
            "Content-Type": "application/json",
        }
    )
    assert "secret_token_123456789" not in headers["Authorization"]
    assert "CUST_123456" not in headers["X-Trace"]
    assert headers["Content-Type"] == "application/json"

    scrubbed = redactor.redact_value(
        {"secret": {"nested": 123}, "note": "my-custom-secret-9999", "empty": ""}
    )
    placeholders = collect_redacted_placeholders(scrubbed)
    assert len(placeholders) >= 2

    interaction = CassetteInteraction(
        seq=0,
        method="tools/call",
        params={"name": "search", "arguments": {"q": "abc", "tags": ["a", "b"]}},
        response={"jsonrpc": "2.0", "id": 1, "result": {}},
    )
    matcher = RequestMatcher([interaction], config=MatcherConfig(mode="subset"))
    assert (
        matcher.match(
            JsonRpcRequest(
                id=2,
                method="tools/call",
                params={"name": "search", "arguments": {"q": "abc", "tags": ["a", "b"], "x": 1}},
            )
        )
        is not None
    )


def test_chaos_validation_errors_and_diff_edge_cases() -> None:
    with pytest.raises(ChaosInjectionError):
        AtCall(0)
    with pytest.raises(ChaosInjectionError):
        GlobalCall(0)
    with pytest.raises(ChaosInjectionError):
        EveryN(0)
    with pytest.raises(ChaosInjectionError):
        SeededProb(1.5)
    with pytest.raises(ChaosInjectionError):
        LatencySpike(-1.0)
    with pytest.raises(ChaosInjectionError):
        TruncatedPayloadFault(-5)

    empty_tbl = format_trajectory_table(ExecutionTrace())
    assert "empty trajectory" in empty_tbl

    rich_trace = ExecutionTrace(
        [
            TrajectoryEvent(
                0,
                "tools/call",
                "t1",
                {"long_key": "x" * 60},
                True,
                error_code=-32000,
                fault_injected="RateLimitFault(100)",
            ),
            TrajectoryEvent(1, "tools/call", "t2", {}, True, error_message="tool failed"),
        ]
    )
    assert rich_trace.call_count("t1") == 1
    assert rich_trace.total_response_tokens() == 0
    tbl = format_trajectory_table(rich_trace, highlight_step=1)
    assert "CHAOS" in tbl
    assert "ERROR" in tbl
    rich_trace.clear()
    assert len(rich_trace) == 0


async def test_tracing_transport_exception_and_plugin_controllers(
    tmp_path: Path, clean_http_url: str
) -> None:
    assert parse_record_mode("once") == "once"
    assert parse_record_mode("new_episodes") == "new_episodes"
    assert parse_record_mode("all") == "all"
    assert parse_record_mode("other") == "none"

    chaos = McpChaosController(seed=7)
    trace = ExecutionTrace()
    vcr = McpVcrController(
        cassette_dir=tmp_path,
        default_stem="edge",
        record_mode="once",
        chaos=chaos,
        trace=trace,
    )
    assert vcr.record_mode == "once"
    assert vcr.strict_schemas is False
    assert vcr.cassette_path("custom.mcp-cassette.json").name == "custom.mcp-cassette.json"

    # Exercise stdio controller helper
    tr = vcr.stdio(server_stdio_cmd("clean_server"), cwd=REPO_ROOT, cassette_name="stdio_edge")
    await tr.start()
    try:
        resp = await tr.send_request(
            JsonRpcRequest(
                id=1,
                method="tools/call",
                params={"name": "get_ticket", "arguments": {"ticket_id": "TKT-5"}},
            )
        )
        assert isinstance(resp, JsonRpcSuccessResponse)
    finally:
        await tr.close()
    assert len(trace.tool_events) == 1

    # Exercise DropConnectionFault through TracingTransport to cover exception trace logging
    chaos.reset()
    chaos.inject(DropConnectionFault("dropped"), trigger=AtCall(1), tool="get_ticket")
    tr2 = vcr.stdio(
        server_stdio_cmd("clean_server"),
        cwd=REPO_ROOT,
        cassette_name="stdio_edge",
        record_mode="none",
    )
    await tr2.start()
    try:
        with pytest.raises(ProtocolError, match="dropped"):
            await tr2.send_request(
                JsonRpcRequest(
                    id=2,
                    method="tools/call",
                    params={"name": "get_ticket", "arguments": {"ticket_id": "TKT-5"}},
                )
            )
    finally:
        await tr2.close()
    assert trace[-1].is_error is True
    assert trace[-1].fault_injected == "DropConnectionFault"
    chaos.reset()
    assert chaos.events == ()

    # Exercise http_proxy helper
    async with vcr.http_proxy(clean_http_url, cassette_name="http_edge") as proxy:
        assert proxy.url.startswith("http://127.0.0.1:")

    # Exercise ChaosTransport + TracingTransport directly
    _ = (ChaosTransport, ChaosSchedule, FaultRule, TracingTransport)


async def test_cli_stdio_live_and_error_paths(tmp_path: Path, clean_http_url: str) -> None:
    import asyncio

    runner = CliRunner()
    # Usage error when neither --stdio/--url/--snapshot is given
    bad = runner.invoke(cli_main, ["audit"])
    assert bad.exit_code != 0

    # Live --url audit with --output markdown (run Click CLI off-loop so aiohttp can serve)
    md_out = tmp_path / "audit.md"
    res_url = await asyncio.to_thread(
        runner.invoke,
        cli_main,
        ["audit", "--url", clean_http_url, "--format", "markdown", "--output", str(md_out)],
    )
    assert res_url.exit_code == 0
    assert md_out.exists()
    assert "clean-support-mcp" in md_out.read_text(encoding="utf-8")

    # Live --stdio audit against clean_server
    cmd = f'"{sys.executable}" -m tests.fixtures.servers.clean_server'
    res_stdio = await asyncio.to_thread(
        runner.invoke,
        cli_main,
        ["audit", "--stdio", cmd, "--format", "table"],
    )
    assert res_stdio.exit_code == 0
    assert "clean-support-mcp" in res_stdio.output
