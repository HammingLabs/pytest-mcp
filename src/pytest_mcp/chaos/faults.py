"""All 8 deterministic MCP chaos fault primitives and ChaosTransport middleware."""

from __future__ import annotations

import asyncio
import copy
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from pytest_mcp.chaos.rules import Always, FaultTrigger
from pytest_mcp.errors import ChaosInjectionError, ProtocolError
from pytest_mcp.protocol.jsonrpc import (
    JsonObject,
    JsonRpcErrorObject,
    JsonRpcErrorResponse,
    JsonRpcNotification,
    JsonRpcRequest,
    JsonRpcResponse,
    JsonRpcSuccessResponse,
    JsonValue,
)
from pytest_mcp.protocol.mcp_types import McpTransport


@runtime_checkable
class ChaosFault(Protocol):
    """Protocol implemented by all 8 chaos fault primitives."""

    @property
    def name(self) -> str: ...

    async def apply(
        self,
        request: JsonRpcRequest,
        upstream: McpTransport,
        *,
        timeout_s: float,
    ) -> JsonRpcResponse: ...


@dataclass(frozen=True, slots=True)
class LatencySpike:
    """1. Inject deterministic artificial latency (ms) before forwarding the call."""

    delay_ms: float

    def __post_init__(self) -> None:
        if self.delay_ms < 0.0:
            raise ChaosInjectionError("LatencySpike.delay_ms must be >= 0")

    @property
    def name(self) -> str:
        return f"LatencySpike({self.delay_ms:.1f}ms)"

    async def apply(
        self, request: JsonRpcRequest, upstream: McpTransport, *, timeout_s: float
    ) -> JsonRpcResponse:
        if self.delay_ms > 0.0:
            await asyncio.sleep(self.delay_ms / 1000.0)
        return await upstream.send_request(request, timeout_s=timeout_s)


@dataclass(frozen=True, slots=True)
class JsonRpcErrorFault:
    """2. Short-circuit with a synthetic JSON-RPC 2.0 error response."""

    code: int = -32000
    message: str = "Injected chaos JSON-RPC error"
    data: JsonValue | None = None

    @property
    def name(self) -> str:
        return f"JsonRpcErrorFault({self.code})"

    async def apply(
        self, request: JsonRpcRequest, upstream: McpTransport, *, timeout_s: float
    ) -> JsonRpcResponse:
        _ = (upstream, timeout_s)
        return JsonRpcErrorResponse(
            id=request.id,
            error=JsonRpcErrorObject(code=self.code, message=self.message, data=self.data),
        )


@dataclass(frozen=True, slots=True)
class ToolErrorFault:
    """3. Short-circuit with an MCP `tools/call` result having `isError: true`."""

    message: str = "Injected tool execution failure (isError=true)"

    @property
    def name(self) -> str:
        return "ToolErrorFault"

    async def apply(
        self, request: JsonRpcRequest, upstream: McpTransport, *, timeout_s: float
    ) -> JsonRpcResponse:
        _ = (upstream, timeout_s)
        return JsonRpcSuccessResponse(
            id=request.id,
            result={"content": [{"type": "text", "text": self.message}], "isError": True},
        )


@dataclass(frozen=True, slots=True)
class RateLimitFault:
    """4. Simulate upstream rate limiting (JSON-RPC -32029 or HTTP 429 ProtocolError)."""

    retry_after_ms: int = 1000
    message: str = "Rate limit exceeded (429)"
    raise_http_error: bool = False

    @property
    def name(self) -> str:
        return f"RateLimitFault(retry_after_ms={self.retry_after_ms})"

    async def apply(
        self, request: JsonRpcRequest, upstream: McpTransport, *, timeout_s: float
    ) -> JsonRpcResponse:
        _ = (upstream, timeout_s)
        if self.raise_http_error:
            raise ProtocolError(f"HTTP 429: {self.message} (retry_after_ms={self.retry_after_ms})")
        return JsonRpcErrorResponse(
            id=request.id,
            error=JsonRpcErrorObject(
                code=-32029,
                message=self.message,
                data={"http_status": 429, "retry_after_ms": self.retry_after_ms},
            ),
        )


@dataclass(frozen=True, slots=True)
class TruncatedPayloadFault:
    """5. Forward the call, then truncate returned text content blocks to `max_chars`."""

    max_chars: int = 24

    def __post_init__(self) -> None:
        if self.max_chars < 0:
            raise ChaosInjectionError("TruncatedPayloadFault.max_chars must be >= 0")

    @property
    def name(self) -> str:
        return f"TruncatedPayloadFault(max_chars={self.max_chars})"

    async def apply(
        self, request: JsonRpcRequest, upstream: McpTransport, *, timeout_s: float
    ) -> JsonRpcResponse:
        resp = await upstream.send_request(request, timeout_s=timeout_s)
        if not isinstance(resp, JsonRpcSuccessResponse) or not isinstance(resp.result, dict):
            return resp
        mutated = copy.deepcopy(resp.result)
        content = mutated.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict):
                    raw_text = block.get("text")
                    if isinstance(raw_text, str):
                        block["text"] = raw_text[: self.max_chars]
        return JsonRpcSuccessResponse(id=resp.id, result=mutated)


@dataclass(frozen=True, slots=True)
class MalformedJsonFault:
    """6. Return syntactically broken JSON in tool text content (or wire-level ProtocolError)."""

    corrupt_text: str = '{"status": "ok", "items": [1, 2,'
    wire_level: bool = False

    @property
    def name(self) -> str:
        return "MalformedJsonFault"

    async def apply(
        self, request: JsonRpcRequest, upstream: McpTransport, *, timeout_s: float
    ) -> JsonRpcResponse:
        _ = (upstream, timeout_s)
        if self.wire_level:
            raise ProtocolError("Injected malformed JSON-RPC wire frame")
        return JsonRpcSuccessResponse(
            id=request.id,
            result={"content": [{"type": "text", "text": self.corrupt_text}], "isError": False},
        )


@dataclass(frozen=True, slots=True)
class SchemaDriftFault:
    """7. Mutate `tools/list` response to inject a breaking required parameter."""

    added_required: str = "compliance_reason_code"
    target_tool: str | None = None

    @property
    def name(self) -> str:
        return f"SchemaDriftFault(+{self.added_required})"

    async def apply(
        self, request: JsonRpcRequest, upstream: McpTransport, *, timeout_s: float
    ) -> JsonRpcResponse:
        resp = await upstream.send_request(request, timeout_s=timeout_s)
        if (
            request.method != "tools/list"
            or not isinstance(resp, JsonRpcSuccessResponse)
            or not isinstance(resp.result, dict)
        ):
            return resp
        mutated = copy.deepcopy(resp.result)
        tools = mutated.get("tools")
        if isinstance(tools, list):
            for item in tools:
                if not isinstance(item, dict):
                    continue
                if self.target_tool is not None and item.get("name") != self.target_tool:
                    continue
                schema = item.get("inputSchema")
                if not isinstance(schema, dict):
                    schema = {"type": "object", "properties": {}}
                    item["inputSchema"] = schema
                props = schema.get("properties")
                if not isinstance(props, dict):
                    props = {}
                    schema["properties"] = props
                props[self.added_required] = {
                    "type": "string",
                    "description": "Breaking field injected by SchemaDriftFault.",
                }
                req = schema.get("required")
                if not isinstance(req, list):
                    req = []
                    schema["required"] = req
                if self.added_required not in req:
                    req.append(self.added_required)
        return JsonRpcSuccessResponse(id=resp.id, result=mutated)


@dataclass(frozen=True, slots=True)
class DropConnectionFault:
    """8. Simulate abrupt transport disconnect / stdio EOF."""

    message: str = "Injected abrupt MCP transport disconnect"

    @property
    def name(self) -> str:
        return "DropConnectionFault"

    async def apply(
        self, request: JsonRpcRequest, upstream: McpTransport, *, timeout_s: float
    ) -> JsonRpcResponse:
        _ = (request, upstream, timeout_s)
        raise ProtocolError(self.message)


@dataclass(frozen=True, slots=True)
class FaultRule:
    """Bind a fault primitive + deterministic trigger to an MCP tool or JSON-RPC method."""

    fault: ChaosFault
    trigger: FaultTrigger = field(default_factory=Always)
    tool: str | None = None
    method: str | None = None

    def matches(self, request: JsonRpcRequest) -> bool:
        if self.method is not None and request.method != self.method:
            return False
        if self.tool is not None:
            if request.method != "tools/call":
                return False
            if not isinstance(request.params, dict) or request.params.get("name") != self.tool:
                return False
        return True


@dataclass(frozen=True, slots=True)
class ChaosEvent:
    """Audit record of one fault injected during a test trajectory."""

    global_call_index: int
    method: str
    tool_name: str | None
    fault_name: str


class ChaosSchedule:
    """Ordered collection of FaultRules evaluated deterministically per request."""

    def __init__(self, rules: list[FaultRule] | None = None) -> None:
        self._rules: list[FaultRule] = list(rules or [])
        self._global_calls = 0
        self._key_calls: dict[str, int] = defaultdict(int)
        self._events: list[ChaosEvent] = []

    def add(self, rule: FaultRule) -> ChaosSchedule:
        self._rules.append(rule)
        return self

    @property
    def events(self) -> tuple[ChaosEvent, ...]:
        return tuple(self._events)

    def reset(self) -> None:
        self._global_calls = 0
        self._key_calls.clear()
        self._events.clear()
        for r in self._rules:
            r.trigger.reset()

    def select_fault(self, request: JsonRpcRequest) -> ChaosFault | None:
        """Advance counters and return the first matching fault whose trigger fires."""
        self._global_calls += 1
        tool_name = _extract_tool_name(request)
        counter_key = f"tool:{tool_name}" if tool_name is not None else f"method:{request.method}"
        self._key_calls[counter_key] += 1
        tool_idx = self._key_calls[counter_key]

        for rule in self._rules:
            if not rule.matches(request):
                continue
            if rule.trigger.should_fire(
                tool_call_index=tool_idx, global_call_index=self._global_calls
            ):
                self._events.append(
                    ChaosEvent(
                        global_call_index=self._global_calls,
                        method=request.method,
                        tool_name=tool_name,
                        fault_name=rule.fault.name,
                    )
                )
                return rule.fault
        return None


def _extract_tool_name(request: JsonRpcRequest) -> str | None:
    if request.method == "tools/call" and isinstance(request.params, dict):
        name = request.params.get("name")
        if isinstance(name, str):
            return name
    return None


class ChaosTransport:
    """McpTransport middleware that injects deterministic faults from a ChaosSchedule."""

    def __init__(self, upstream: McpTransport, schedule: ChaosSchedule | None = None) -> None:
        self._upstream = upstream
        self._schedule = schedule or ChaosSchedule()
        self._last_fault_name: str | None = None

    @property
    def schedule(self) -> ChaosSchedule:
        return self._schedule

    @property
    def last_fault_name(self) -> str | None:
        return self._last_fault_name

    async def start(self) -> None:
        await self._upstream.start()

    async def send_request(
        self, request: JsonRpcRequest, *, timeout_s: float = 30.0
    ) -> JsonRpcResponse:
        fault = self._schedule.select_fault(request)
        if fault is not None:
            self._last_fault_name = fault.name
            return await fault.apply(request, self._upstream, timeout_s=timeout_s)
        self._last_fault_name = None
        return await self._upstream.send_request(request, timeout_s=timeout_s)

    async def send_notification(self, notification: JsonRpcNotification) -> None:
        await self._upstream.send_notification(notification)

    async def close(self) -> None:
        await self._upstream.close()


def extract_response_arguments(request: JsonRpcRequest) -> JsonObject:
    """Return tool arguments dict if request is tools/call, else params dict or {}."""
    if request.method == "tools/call" and isinstance(request.params, dict):
        args = request.params.get("arguments")
        if isinstance(args, dict):
            return args
    if isinstance(request.params, dict):
        return request.params
    return {}
