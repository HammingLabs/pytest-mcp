"""Flaky reference MCP server: deterministic stateful errors + synthetic secrets for VCR tests."""

from __future__ import annotations

import asyncio
import json

from pytest_mcp.protocol.jsonrpc import JsonObject, JsonRpcRequest, JsonValue
from pytest_mcp.protocol.mcp_types import McpToolDefinition
from tests.fixtures.servers.base import (
    HttpOverrideResponse,
    JsonRpcCallFailure,
    MockMcpServer,
    run_cli_server,
)

# Deliberately synthetic test-only secret strings (never real credentials)
SYNTHETIC_OPENAI_KEY = "sk-proj-test0000000000000000000000000000000000000000"
SYNTHETIC_GITHUB_PAT = "ghp_TestToken00000000000000000000000000000"
SYNTHETIC_AWS_KEY = "AKIAIOSFODNN7EXAMPLE"


def _flaky_tools() -> list[McpToolDefinition]:
    return [
        McpToolDefinition(
            name="fetch_quote",
            description="Fetch a deterministic price quote; fails on call #2 over JSON-RPC.",
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Ticker symbol."},
                },
                "required": ["symbol"],
                "additionalProperties": False,
            },
        ),
        McpToolDefinition(
            name="fetch_secret_echo",
            description="Return a payload containing synthetic tokens to verify VCR redaction.",
            input_schema={
                "type": "object",
                "properties": {
                    "api_key": {"type": "string", "description": "Caller-supplied token."},
                },
                "required": ["api_key"],
                "additionalProperties": False,
            },
        ),
        McpToolDefinition(
            name="slow_query",
            description="Simulate slow backend latency.",
            input_schema={
                "type": "object",
                "properties": {
                    "delay_ms": {"type": "integer", "description": "Artificial delay in ms."},
                },
                "additionalProperties": False,
            },
        ),
    ]


class FlakyMcpServer(MockMcpServer):
    """Deterministic stateful server with predictable failures and synthetic secret payloads."""

    def __init__(self, *, use_sse: bool = False, fail_http_429_on_call: int | None = None) -> None:
        super().__init__(
            name="flaky-quotes-mcp",
            version="0.9.0",
            tools=_flaky_tools(),
            use_sse=use_sse,
            stderr_banner="flaky-quotes-mcp ready",
        )
        self._quote_calls = 0
        self._fail_http_429_on_call = fail_http_429_on_call

    async def maybe_http_override(
        self, request: JsonRpcRequest, headers: dict[str, str]
    ) -> HttpOverrideResponse | None:
        _ = headers
        if (
            self._fail_http_429_on_call is not None
            and request.method == "tools/call"
            and isinstance(request.params, dict)
            and request.params.get("name") == "fetch_quote"
        ):
            next_idx = self._quote_calls + 1
            if next_idx == self._fail_http_429_on_call:
                self._quote_calls = next_idx
                return HttpOverrideResponse(
                    status=429,
                    body=json.dumps({"error": "rate limit exceeded"}),
                    headers={"Retry-After": "1"},
                )
        return None

    async def handle_tool_call(self, tool_name: str, arguments: JsonObject) -> JsonValue:
        if tool_name == "fetch_quote":
            self._quote_calls += 1
            if self._quote_calls == 2:
                raise JsonRpcCallFailure(
                    code=-32000,
                    message="Transient upstream rate limit",
                    data={"retry_after_ms": 250, "attempt": self._quote_calls},
                )
            sym = str(arguments.get("symbol", "ACME"))
            body: JsonObject = {
                "symbol": sym,
                "price": 142.5 + self._quote_calls,
                "call_index": self._quote_calls,
            }
            return {"content": [{"type": "text", "text": json.dumps(body)}], "isError": False}

        if tool_name == "fetch_secret_echo":
            supplied = str(arguments.get("api_key", ""))
            body = {
                "authorization": f"Bearer {SYNTHETIC_OPENAI_KEY}",
                "github_token": SYNTHETIC_GITHUB_PAT,
                "aws_key": SYNTHETIC_AWS_KEY,
                "echoed": supplied,
                "safe_field": "visible-ok",
            }
            return {"content": [{"type": "text", "text": json.dumps(body)}], "isError": False}

        if tool_name == "slow_query":
            raw_delay = arguments.get("delay_ms", 50)
            delay_ms = int(raw_delay) if isinstance(raw_delay, int) else 50
            await asyncio.sleep(min(delay_ms, 500) / 1000.0)
            return {
                "content": [{"type": "text", "text": json.dumps({"delayed_ms": delay_ms})}],
                "isError": False,
            }

        raise JsonRpcCallFailure(code=-32601, message=f"Unknown tool: {tool_name}")


def build_flaky_server() -> FlakyMcpServer:
    return FlakyMcpServer()


if __name__ == "__main__":
    run_cli_server(build_flaky_server)
