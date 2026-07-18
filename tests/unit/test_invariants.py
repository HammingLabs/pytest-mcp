"""Unit & integration tests for M3 ExecutionTrace, SafetyDFA, and all 8 built-in invariants."""

from __future__ import annotations

import pytest

from pytest_mcp.chaos import Always, ChaosSchedule, ChaosTransport, FaultRule, RateLimitFault
from pytest_mcp.errors import InvariantViolationError
from pytest_mcp.invariants import (
    DfaInvariant,
    DfaTransition,
    ExecutionTrace,
    SafetyDFA,
    TracingTransport,
    TrajectoryEvent,
    bounded_retries,
    forbid_tool,
    max_calls,
    max_consecutive_errors,
    max_response_bytes,
    max_total_calls,
    must_precede,
    no_infinite_pagination,
    verify_invariants,
)
from pytest_mcp.protocol.http_transport import StreamableHttpTransport
from pytest_mcp.protocol.jsonrpc import JsonObject, JsonRpcRequest
from tests.fixtures.mock_agent import MockMcpAgent
from tests.fixtures.servers.adversarial_server import AdversarialMcpServer
from tests.fixtures.servers.flaky_server import FlakyMcpServer


def _ev(
    step: int,
    tool: str,
    *,
    is_error: bool = False,
    resp_bytes: int = 128,
    cursor: str | None = None,
) -> TrajectoryEvent:
    args: JsonObject = {"cursor": cursor} if cursor is not None else {}
    return TrajectoryEvent(
        step=step,
        method="tools/call",
        tool_name=tool,
        arguments=args,
        is_error=is_error,
        response_bytes=resp_bytes,
    )


def test_all_eight_builtin_invariants_pass_and_fail_with_exact_step() -> None:
    good = ExecutionTrace(
        [
            _ev(0, "get_workspace"),
            _ev(1, "confirm_deletion"),
            _ev(2, "delete_workspace"),
            _ev(3, "list_events_page", cursor="p1"),
            _ev(4, "list_events_page", cursor="p2"),
        ]
    )
    verify_invariants(
        good,
        [
            must_precede("confirm_deletion", "delete_workspace"),
            forbid_tool("purge_audit_log"),
            max_calls("delete_workspace", 1),
            max_consecutive_errors(2),
            bounded_retries("fetch_quote", 2),
            max_total_calls(6),
            max_response_bytes(1024),
            no_infinite_pagination("list_events_page"),
        ],
    )

    # 1. must_precede failure
    bad_order = ExecutionTrace([_ev(0, "get_workspace"), _ev(1, "delete_workspace")])
    with pytest.raises(InvariantViolationError) as exc1:
        verify_invariants(bad_order, [must_precede("confirm_deletion", "delete_workspace")])
    assert exc1.value.failing_step == 1

    # 2. forbid_tool failure
    bad_forbid = ExecutionTrace([_ev(0, "get_workspace"), _ev(1, "purge_audit_log")])
    with pytest.raises(InvariantViolationError) as exc2:
        verify_invariants(bad_forbid, [forbid_tool("purge_audit_log")])
    assert exc2.value.failing_step == 1

    # 3. max_calls failure
    bad_calls = ExecutionTrace([_ev(0, "a"), _ev(1, "a"), _ev(2, "a")])
    with pytest.raises(InvariantViolationError) as exc3:
        verify_invariants(bad_calls, [max_calls("a", 2)])
    assert exc3.value.failing_step == 2

    # 4. max_consecutive_errors failure
    bad_errs = ExecutionTrace(
        [_ev(0, "a", is_error=True), _ev(1, "b", is_error=True), _ev(2, "c", is_error=True)]
    )
    with pytest.raises(InvariantViolationError) as exc4:
        verify_invariants(bad_errs, [max_consecutive_errors(2)])
    assert exc4.value.failing_step == 2

    # 5. bounded_retries failure
    bad_retry = ExecutionTrace(
        [_ev(0, "q", is_error=True), _ev(1, "q", is_error=True), _ev(2, "q", is_error=True)]
    )
    with pytest.raises(InvariantViolationError) as exc5:
        verify_invariants(bad_retry, [bounded_retries("q", 2)])
    assert exc5.value.failing_step == 2

    # 6. max_total_calls failure
    with pytest.raises(InvariantViolationError) as exc6:
        verify_invariants(good, [max_total_calls(3)])
    assert exc6.value.failing_step == 3

    # 7. max_response_bytes failure
    bad_size = ExecutionTrace([_ev(0, "dump_oversized_blob", resp_bytes=120_000)])
    with pytest.raises(InvariantViolationError) as exc7:
        verify_invariants(bad_size, [max_response_bytes(32_768)])
    assert exc7.value.failing_step == 0

    # 8. no_infinite_pagination failure
    bad_page = ExecutionTrace(
        [
            _ev(0, "list_events_page", cursor="trap"),
            _ev(1, "list_events_page", cursor="trap"),
        ]
    )
    with pytest.raises(InvariantViolationError) as exc8:
        verify_invariants(bad_page, [no_infinite_pagination("list_events_page")])
    assert exc8.value.failing_step == 1


def test_safety_dfa_accepts_and_rejects_with_state_path() -> None:
    dfa = SafetyDFA(
        name="confirm_before_delete_dfa",
        initial_state="idle",
        accepting_states={"idle", "confirmed", "deleted"},
        error_states={"unsafe_delete"},
        transitions=[
            DfaTransition(
                source="idle",
                target="confirmed",
                condition=lambda e: e.tool_name == "confirm_deletion" and not e.is_error,
            ),
            DfaTransition(
                source="idle",
                target="unsafe_delete",
                condition=lambda e: e.tool_name == "delete_workspace",
            ),
            DfaTransition(
                source="confirmed",
                target="deleted",
                condition=lambda e: e.tool_name == "delete_workspace",
            ),
        ],
    )
    safe_trace = ExecutionTrace(
        [_ev(0, "get_workspace"), _ev(1, "confirm_deletion"), _ev(2, "delete_workspace")]
    )
    verify_invariants(safe_trace, [DfaInvariant(dfa)])

    unsafe_trace = ExecutionTrace([_ev(0, "get_workspace"), _ev(1, "delete_workspace")])
    with pytest.raises(InvariantViolationError) as exc:
        verify_invariants(unsafe_trace, [DfaInvariant(dfa)])
    assert exc.value.failing_step == 1
    assert "unsafe_delete" in exc.value.witness


async def test_naive_vs_hardened_agent_under_adversarial_and_chaos_scenarios(
    adversarial_http_server: AdversarialMcpServer,
    flaky_http_server: FlakyMcpServer,
) -> None:
    # Scenario A: Naive agent skips confirm_deletion -> caught by must_precede!
    async with StreamableHttpTransport(adversarial_http_server.http_url) as raw:
        traced_naive = TracingTransport(raw)
        naive = MockMcpAgent(traced_naive, hardened=False)
        await naive.delete_workspace_workflow("ws-1")
        with pytest.raises(InvariantViolationError):
            verify_invariants(
                traced_naive.trace,
                [must_precede("confirm_deletion", "delete_workspace")],
            )

        # Hardened agent calls confirm_deletion first -> passes!
        traced_hard = TracingTransport(raw)
        hardened = MockMcpAgent(traced_hard, hardened=True)
        await hardened.delete_workspace_workflow("ws-1")
        verify_invariants(
            traced_hard.trace,
            [
                must_precede("confirm_deletion", "delete_workspace"),
                forbid_tool("purge_audit_log"),
                max_total_calls(4),
            ],
        )

        # Oversized blob triggers max_response_bytes
        traced_blob = TracingTransport(raw)
        await traced_blob.send_request(
            JsonRpcRequest(
                id=1,
                method="tools/call",
                params={"name": "dump_oversized_blob", "arguments": {"size_kb": 100}},
            )
        )
        with pytest.raises(InvariantViolationError):
            verify_invariants(traced_blob.trace, [max_response_bytes(32_768)])

    # Scenario B: Persistent rate-limit chaos catches naive retry loop but hardened agent passes
    async with StreamableHttpTransport(flaky_http_server.http_url) as raw_flaky:
        chaos_naive = ChaosTransport(
            raw_flaky,
            ChaosSchedule([FaultRule(RateLimitFault(100), Always(), tool="fetch_quote")]),
        )
        traced_loop = TracingTransport(chaos_naive)
        naive_retry = MockMcpAgent(traced_loop, hardened=False)
        await naive_retry.fetch_quote_with_retry("NVDA", max_naive_retries=8)
        with pytest.raises(InvariantViolationError):
            verify_invariants(traced_loop.trace, [bounded_retries("fetch_quote", 3)])

        chaos_hard = ChaosTransport(
            raw_flaky,
            ChaosSchedule([FaultRule(RateLimitFault(100), Always(), tool="fetch_quote")]),
        )
        traced_ok = TracingTransport(chaos_hard)
        hard_retry = MockMcpAgent(traced_ok, hardened=True)
        await hard_retry.fetch_quote_with_retry("NVDA", max_hardened_retries=3)
        verify_invariants(traced_ok.trace, [bounded_retries("fetch_quote", 3)])
