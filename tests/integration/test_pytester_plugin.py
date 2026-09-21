"""End-to-end pytest plugin tests via pytest's official `pytester` harness."""

from __future__ import annotations

import pytest

from pytest_mcp.invariants.trace import ExecutionTrace, TrajectoryEvent
from pytest_mcp.plugin.diff import format_trajectory_diff, format_trajectory_table

pytest_plugins = ["pytester"]


def test_trajectory_table_and_diff_formatters() -> None:
    t1 = ExecutionTrace(
        [
            TrajectoryEvent(
                0, "tools/call", "get_workspace", {"id": "w1"}, False, response_bytes=80
            ),
            TrajectoryEvent(
                1,
                "tools/call",
                "delete_workspace",
                {"id": "w1"},
                False,
                response_bytes=64,
            ),
        ]
    )
    t2 = ExecutionTrace(
        [
            TrajectoryEvent(
                0, "tools/call", "get_workspace", {"id": "w1"}, False, response_bytes=80
            ),
            TrajectoryEvent(
                1,
                "tools/call",
                "confirm_deletion",
                {"id": "w1"},
                False,
                response_bytes=64,
            ),
        ]
    )
    table = format_trajectory_table(
        t1,
        highlight_step=1,
        invariant_name="must_precede(confirm_deletion -> delete_workspace)",
        witness="failed at step 1",
    )
    assert "<<< VIOLATION" in table
    assert "delete_workspace" in table

    diff = format_trajectory_diff(t2, t1)
    assert "-step=1 OK confirm_deletion" in diff
    assert "+step=1 OK delete_workspace" in diff


def test_pytester_plugin_vcr_chaos_and_teardown_invariants(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_agent_e2e="""
import pytest
from pytest_mcp import (
    AtCall,
    JsonRpcRequest,
    RateLimitFault,
    bounded_retries,
    must_precede,
)
from pytest_mcp.protocol.jsonrpc import (
    JsonRpcNotification,
    JsonRpcResponse,
    JsonRpcSuccessResponse,
)


class StubTransport:
    async def start(self) -> None:
        return None

    async def send_request(
        self, request: JsonRpcRequest, *, timeout_s: float = 30.0
    ) -> JsonRpcResponse:
        return JsonRpcSuccessResponse(
            id=request.id,
            result={"content": [{"type": "text", "text": "ok"}], "isError": False},
        )

    async def send_notification(self, notification: JsonRpcNotification) -> None:
        return None

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_safe_workflow_passes(mcp_vcr, mcp_chaos, mcp_invariants, mcp_trace):
    mcp_chaos.inject(RateLimitFault(100), trigger=AtCall(1), tool="get_workspace")
    mcp_invariants.require(
        must_precede("confirm_deletion", "delete_workspace"),
        bounded_retries("get_workspace", 2),
    )
    transport = mcp_vcr.wrap(StubTransport(), cassette_name="safe_flow")
    await transport.start()
    try:
        for rid, name in (
            (1, "get_workspace"),
            (2, "get_workspace"),
            (3, "confirm_deletion"),
            (4, "delete_workspace"),
        ):
            await transport.send_request(
                JsonRpcRequest(
                    id=rid,
                    method="tools/call",
                    params={"name": name, "arguments": {}},
                )
            )
    finally:
        await transport.close()
    assert len(mcp_trace) == 4


@pytest.mark.asyncio
async def test_unsafe_workflow_fails_on_teardown(mcp_vcr, mcp_invariants):
    mcp_invariants.require(must_precede("confirm_deletion", "delete_workspace"))
    transport = mcp_vcr.wrap(StubTransport(), cassette_name="unsafe_flow")
    await transport.start()
    try:
        await transport.send_request(
            JsonRpcRequest(
                id=1,
                method="tools/call",
                params={"name": "delete_workspace", "arguments": {}},
            )
        )
    finally:
        await transport.close()
"""
    )

    # First run: record cassettes (--mcp-record=once)
    # Test 2 passes body then fails during fixture teardown -> passed=2, errors=1
    res1 = pytester.runpytest("--mcp-record=once", "-o", "asyncio_mode=auto")
    res1.assert_outcomes(passed=2, errors=1)
    res1.stdout.fnmatch_lines(["*Invariant violation: must_precede*", "*<<< VIOLATION*"])

    # Second run: pure offline replay (--mcp-record=none) succeeds for safe_flow
    res2 = pytester.runpytest(
        "-k", "test_safe_workflow_passes", "--mcp-record=none", "-o", "asyncio_mode=auto"
    )
    res2.assert_outcomes(passed=1)
