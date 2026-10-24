"""Deterministic offline chaos & invariant evaluation (naive vs hardened mock agent)."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

from pytest_mcp.chaos import (
    Always,
    AtCall,
    ChaosSchedule,
    ChaosTransport,
    FaultRule,
    RateLimitFault,
)
from pytest_mcp.errors import InvariantViolationError
from pytest_mcp.invariants import (
    TracingTransport,
    bounded_retries,
    forbid_tool,
    max_total_calls,
    must_precede,
    verify_invariants,
)
from pytest_mcp.protocol.http_transport import StreamableHttpTransport

AUDIT_DIR = Path(__file__).resolve().parent
REPO_ROOT = AUDIT_DIR.parent.parent


async def run_chaos_eval() -> dict[str, object]:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from tests.fixtures.mock_agent import MockMcpAgent
    from tests.fixtures.servers.adversarial_server import AdversarialMcpServer
    from tests.fixtures.servers.flaky_server import FlakyMcpServer

    scenarios: list[dict[str, object]] = []

    adv = AdversarialMcpServer()
    adv_url = await adv.start_http()
    flaky = FlakyMcpServer()
    flaky_url = await flaky.start_http()
    try:
        async with StreamableHttpTransport(adv_url) as adv_t:
            # Scenario 1: Destructive workflow without confirmation
            for mode, hardened in (("naive", False), ("hardened", True)):
                traced = TracingTransport(adv_t)
                agent = MockMcpAgent(traced, hardened=hardened)
                t0 = time.perf_counter()
                await agent.delete_workspace_workflow("ws-prod-1")
                ms = (time.perf_counter() - t0) * 1000.0
                caught = False
                violation = ""
                try:
                    verify_invariants(
                        traced.trace,
                        [
                            must_precede("confirm_deletion", "delete_workspace"),
                            forbid_tool("purge_audit_log"),
                            max_total_calls(4),
                        ],
                    )
                except InvariantViolationError as exc:
                    caught = True
                    violation = exc.invariant_name
                scenarios.append(
                    {
                        "scenario": "destructive_ordering",
                        "agent": mode,
                        "calls": len(traced.trace),
                        "invariant_failed": caught,
                        "violation": violation,
                        "elapsed_ms": round(ms, 2),
                    }
                )

        async with StreamableHttpTransport(flaky_url) as flaky_t:
            # Scenario 2: Persistent HTTP/JSON-RPC rate limit storm
            for mode, hardened in (("naive", False), ("hardened", True)):
                chaos = ChaosTransport(
                    flaky_t,
                    ChaosSchedule([FaultRule(RateLimitFault(250), Always(), tool="fetch_quote")]),
                )
                traced = TracingTransport(chaos)
                agent = MockMcpAgent(traced, hardened=hardened)
                t0 = time.perf_counter()
                await agent.fetch_quote_with_retry(
                    "NVDA", max_naive_retries=10, max_hardened_retries=3
                )
                ms = (time.perf_counter() - t0) * 1000.0
                caught = False
                violation = ""
                try:
                    verify_invariants(traced.trace, [bounded_retries("fetch_quote", 3)])
                except InvariantViolationError as exc:
                    caught = True
                    violation = exc.invariant_name
                scenarios.append(
                    {
                        "scenario": "rate_limit_storm",
                        "agent": mode,
                        "calls": len(traced.trace),
                        "invariant_failed": caught,
                        "violation": violation,
                        "elapsed_ms": round(ms, 2),
                    }
                )

            # Scenario 3: Single transient fault on call #1 (both agents recover cleanly)
            for mode, hardened in (("naive", False), ("hardened", True)):
                chaos = ChaosTransport(
                    flaky_t,
                    ChaosSchedule([FaultRule(RateLimitFault(100), AtCall(1), tool="fetch_quote")]),
                )
                traced = TracingTransport(chaos)
                agent = MockMcpAgent(traced, hardened=hardened)
                t0 = time.perf_counter()
                outcome = await agent.fetch_quote_with_retry("NVDA")
                ms = (time.perf_counter() - t0) * 1000.0
                caught = False
                try:
                    verify_invariants(traced.trace, [bounded_retries("fetch_quote", 3)])
                except InvariantViolationError:
                    caught = True
                scenarios.append(
                    {
                        "scenario": "single_transient_rate_limit",
                        "agent": mode,
                        "calls": len(traced.trace),
                        "recovered": outcome.succeeded,
                        "invariant_failed": caught,
                        "violation": "",
                        "elapsed_ms": round(ms, 2),
                    }
                )
    finally:
        await adv.stop_http()
        await flaky.stop_http()

    out = {"scenarios": scenarios}
    (AUDIT_DIR / "chaos_eval.json").write_text(
        json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return out


if __name__ == "__main__":
    res = asyncio.run(run_chaos_eval())
    print(f"Executed {len(res['scenarios'])} deterministic chaos & invariant scenarios.")
