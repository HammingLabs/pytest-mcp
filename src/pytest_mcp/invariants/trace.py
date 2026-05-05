"""ExecutionTrace data model and TracingTransport middleware."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from pytest_mcp.chaos.faults import ChaosTransport
from pytest_mcp.lint.tokenizers import count_tokens
from pytest_mcp.protocol.jsonrpc import (
    JsonObject,
    JsonRpcErrorResponse,
    JsonRpcNotification,
    JsonRpcRequest,
    JsonRpcResponse,
    JsonRpcSuccessResponse,
    JsonValue,
)
from pytest_mcp.protocol.mcp_types import McpTransport


@dataclass(frozen=True, slots=True)
class TrajectoryEvent:
    """Single observed MCP request/response event in an agent trajectory."""

    step: int
    method: str
    tool_name: str | None
    arguments: JsonObject
    is_error: bool
    error_code: int | None = None
    error_message: str | None = None
    response_bytes: int = 0
    response_tokens: int = 0
    latency_ms: float = 0.0
    fault_injected: str | None = None
    response_result: JsonValue | None = None

    @property
    def label(self) -> str:
        """Compact label for witness formatting (tool name or JSON-RPC method)."""
        return self.tool_name if self.tool_name is not None else self.method


class ExecutionTrace:
    """Ordered sequence of MCP TrajectoryEvents captured during a test run."""

    def __init__(self, events: Sequence[TrajectoryEvent] = ()) -> None:
        self._events: list[TrajectoryEvent] = list(events)

    def append(self, event: TrajectoryEvent) -> None:
        self._events.append(event)

    @property
    def events(self) -> tuple[TrajectoryEvent, ...]:
        return tuple(self._events)

    @property
    def tool_events(self) -> tuple[TrajectoryEvent, ...]:
        return tuple(e for e in self._events if e.method == "tools/call")

    def __len__(self) -> int:
        return len(self._events)

    def __getitem__(self, index: int) -> TrajectoryEvent:
        return self._events[index]

    def __iter__(self) -> Iterator[TrajectoryEvent]:
        return iter(self._events)

    def call_count(self, tool_name: str) -> int:
        return sum(1 for e in self._events if e.tool_name == tool_name)

    def total_response_tokens(self) -> int:
        return sum(e.response_tokens for e in self._events)

    def clear(self) -> None:
        self._events.clear()


class TracingTransport:
    """McpTransport wrapper that records every request/response into an ExecutionTrace."""

    def __init__(
        self,
        upstream: McpTransport,
        trace: ExecutionTrace | None = None,
    ) -> None:
        self._upstream = upstream
        self._trace = trace if trace is not None else ExecutionTrace()

    @property
    def trace(self) -> ExecutionTrace:
        return self._trace

    async def start(self) -> None:
        await self._upstream.start()

    async def send_request(
        self, request: JsonRpcRequest, *, timeout_s: float = 30.0
    ) -> JsonRpcResponse:
        tool_name: str | None = None
        arguments: JsonObject = {}
        if request.method == "tools/call" and isinstance(request.params, dict):
            raw_name = request.params.get("name")
            if isinstance(raw_name, str):
                tool_name = raw_name
            raw_args = request.params.get("arguments")
            if isinstance(raw_args, dict):
                arguments = raw_args
        elif isinstance(request.params, dict):
            arguments = request.params

        t0 = time.perf_counter()
        try:
            resp = await self._upstream.send_request(request, timeout_s=timeout_s)
        except Exception as exc:
            latency_ms = (time.perf_counter() - t0) * 1000.0
            fault_name = (
                self._upstream.last_fault_name
                if isinstance(self._upstream, ChaosTransport)
                else None
            )
            self._trace.append(
                TrajectoryEvent(
                    step=len(self._trace),
                    method=request.method,
                    tool_name=tool_name,
                    arguments=arguments,
                    is_error=True,
                    error_code=None,
                    error_message=str(exc),
                    response_bytes=0,
                    response_tokens=0,
                    latency_ms=latency_ms,
                    fault_injected=fault_name,
                    response_result=None,
                )
            )
            raise

        latency_ms = (time.perf_counter() - t0) * 1000.0
        fault_name = (
            self._upstream.last_fault_name if isinstance(self._upstream, ChaosTransport) else None
        )
        raw_resp_str = json.dumps(resp.to_dict(), separators=(",", ":"), sort_keys=True)
        resp_bytes = len(raw_resp_str.encode("utf-8"))
        resp_tokens = count_tokens(raw_resp_str, "o200k_base")

        is_err = False
        err_code: int | None = None
        err_msg: str | None = None
        result_val: JsonValue | None = None

        if isinstance(resp, JsonRpcErrorResponse):
            is_err = True
            err_code = resp.error.code
            err_msg = resp.error.message
        elif isinstance(resp, JsonRpcSuccessResponse):
            result_val = resp.result
            if isinstance(resp.result, dict) and resp.result.get("isError") is True:
                is_err = True
                err_msg = "MCP tool returned isError=true"

        self._trace.append(
            TrajectoryEvent(
                step=len(self._trace),
                method=request.method,
                tool_name=tool_name,
                arguments=arguments,
                is_error=is_err,
                error_code=err_code,
                error_message=err_msg,
                response_bytes=resp_bytes,
                response_tokens=resp_tokens,
                latency_ms=latency_ms,
                fault_injected=fault_name,
                response_result=result_val,
            )
        )
        return resp

    async def send_notification(self, notification: JsonRpcNotification) -> None:
        await self._upstream.send_notification(notification)

    async def close(self) -> None:
        await self._upstream.close()
