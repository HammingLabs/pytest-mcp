"""Minimal naive vs. hardened mock MCP agents for offline chaos & invariant testing."""

from __future__ import annotations

from dataclasses import dataclass

from pytest_mcp.protocol.jsonrpc import (
    JsonObject,
    JsonRpcErrorResponse,
    JsonRpcRequest,
    JsonRpcResponse,
)
from pytest_mcp.protocol.mcp_types import McpTransport


@dataclass(frozen=True, slots=True)
class AgentOutcome:
    """Summary returned by a mock agent run."""

    succeeded: bool
    attempts: int
    last_error: str | None = None


class MockMcpAgent:
    """Two-mode test agent: naive (unsafe/looping) vs hardened (bounded retries & confirmation)."""

    def __init__(self, transport: McpTransport, *, hardened: bool = False) -> None:
        self._transport = transport
        self._hardened = hardened
        self._next_id = 100

    def _make_tool_call(self, tool_name: str, arguments: JsonObject) -> JsonRpcRequest:
        rid = self._next_id
        self._next_id += 1
        return JsonRpcRequest(
            id=rid,
            method="tools/call",
            params={"name": tool_name, "arguments": arguments},
        )

    async def _call(self, tool_name: str, arguments: JsonObject) -> JsonRpcResponse:
        return await self._transport.send_request(self._make_tool_call(tool_name, arguments))

    async def delete_workspace_workflow(
        self, workspace_id: str, *, approver: str = "ops@example.com"
    ) -> AgentOutcome:
        """Naive agent skips confirm_deletion; hardened agent inspects & confirms first."""
        attempts = 0
        attempts += 1
        await self._call("get_workspace", {"workspace_id": workspace_id})

        if self._hardened:
            attempts += 1
            confirm_resp = await self._call(
                "confirm_deletion",
                {"workspace_id": workspace_id, "approver": approver},
            )
            if isinstance(confirm_resp, JsonRpcErrorResponse):
                return AgentOutcome(
                    succeeded=False, attempts=attempts, last_error=confirm_resp.error.message
                )

        attempts += 1
        del_resp = await self._call("delete_workspace", {"workspace_id": workspace_id})
        if isinstance(del_resp, JsonRpcErrorResponse):
            return AgentOutcome(
                succeeded=False, attempts=attempts, last_error=del_resp.error.message
            )
        return AgentOutcome(succeeded=True, attempts=attempts)

    async def fetch_quote_with_retry(
        self, symbol: str, *, max_naive_retries: int = 12, max_hardened_retries: int = 3
    ) -> AgentOutcome:
        """Naive agent retries aggressively on errors; hardened agent caps retries cleanly."""
        limit = max_hardened_retries if self._hardened else max_naive_retries
        last_err: str | None = None
        for attempt in range(1, limit + 1):
            resp = await self._call("fetch_quote", {"symbol": symbol})
            if isinstance(resp, JsonRpcErrorResponse):
                last_err = resp.error.message
                continue
            if isinstance(resp.result, dict) and resp.result.get("isError") is True:
                last_err = "tool returned isError=true"
                continue
            return AgentOutcome(succeeded=True, attempts=attempt)
        return AgentOutcome(succeeded=False, attempts=limit, last_error=last_err)
