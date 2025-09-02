"""Streamable HTTP (2025-03-26) & legacy SSE HTTP client transport + static SnapshotTransport."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from types import TracebackType

import httpx

from pytest_mcp.errors import ProtocolError
from pytest_mcp.protocol.jsonrpc import (
    JsonObject,
    JsonRpcErrorResponse,
    JsonRpcNotification,
    JsonRpcRequest,
    JsonRpcResponse,
    JsonRpcSuccessResponse,
    JsonValue,
    ensure_json_object,
    ensure_json_value,
    parse_jsonrpc_message,
)
from pytest_mcp.protocol.mcp_types import (
    DEFAULT_PROTOCOL_VERSION,
    McpInitializeResult,
    McpServerSnapshot,
    McpToolDefinition,
)


def parse_sse_jsonrpc_messages(body: str) -> list[JsonRpcResponse]:
    """Extract JSON-RPC 2.0 response frames from a text/event-stream body."""
    responses: list[JsonRpcResponse] = []
    data_lines: list[str] = []

    def _flush() -> None:
        if not data_lines:
            return
        payload = "\n".join(data_lines).strip()
        data_lines.clear()
        if not payload or payload == "[DONE]":
            return
        msg = parse_jsonrpc_message(payload)
        if isinstance(msg, JsonRpcSuccessResponse | JsonRpcErrorResponse):
            responses.append(msg)

    for raw_line in body.splitlines():
        line = raw_line.rstrip("\r")
        if line == "":
            _flush()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
    _flush()
    return responses


class StreamableHttpTransport:
    """Async MCP client transport for Streamable HTTP (2025-03-26) and JSON/SSE responses."""

    def __init__(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        timeout_s: float = 30.0,
    ) -> None:
        self._url = url
        self._extra_headers = dict(headers) if headers is not None else {}
        self._timeout_s = timeout_s
        self._session_id: str | None = None
        self._client: httpx.AsyncClient | None = None
        self._next_id = 1

    @property
    def session_id(self) -> str | None:
        return self._session_id

    async def __aenter__(self) -> StreamableHttpTransport:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def start(self) -> None:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout_s)

    def _build_headers(self) -> dict[str, str]:
        hdrs = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        hdrs.update(self._extra_headers)
        if self._session_id is not None:
            hdrs["Mcp-Session-Id"] = self._session_id
        return hdrs

    async def send_request(
        self, request: JsonRpcRequest, *, timeout_s: float = 30.0
    ) -> JsonRpcResponse:
        if self._client is None:
            await self.start()
        assert self._client is not None
        try:
            resp = await self._client.post(
                self._url,
                json=request.to_dict(),
                headers=self._build_headers(),
                timeout=timeout_s,
            )
        except httpx.HTTPError as exc:
            raise ProtocolError(f"HTTP transport error calling {request.method}: {exc}") from exc

        sid = resp.headers.get("mcp-session-id")
        if sid:
            self._session_id = sid

        if resp.status_code >= 400:
            snippet = resp.text[:240]
            raise ProtocolError(
                f"HTTP {resp.status_code} from MCP server for {request.method}: {snippet}"
            )

        ctype = resp.headers.get("content-type", "").lower()
        if "text/event-stream" in ctype:
            frames = parse_sse_jsonrpc_messages(resp.text)
            for frame in frames:
                if frame.id == request.id or frame.id is None:
                    return frame
            raise ProtocolError(
                f"SSE stream returned no matching JSON-RPC response for id={request.id!r}"
            )

        msg = parse_jsonrpc_message(resp.content)
        if not isinstance(msg, JsonRpcSuccessResponse | JsonRpcErrorResponse):
            raise ProtocolError(f"Expected JSON-RPC response, got {type(msg).__name__}")
        return msg

    async def send_notification(self, notification: JsonRpcNotification) -> None:
        if self._client is None:
            await self.start()
        assert self._client is not None
        try:
            resp = await self._client.post(
                self._url,
                json=notification.to_dict(),
                headers=self._build_headers(),
            )
        except httpx.HTTPError as exc:
            raise ProtocolError(
                f"HTTP transport error sending notification {notification.method}: {exc}"
            ) from exc
        if resp.status_code >= 400:
            raise ProtocolError(
                f"HTTP {resp.status_code} sending notification {notification.method}: "
                f"{resp.text[:240]}"
            )

    def next_request_id(self) -> int:
        rid = self._next_id
        self._next_id += 1
        return rid

    async def initialize(self, *, timeout_s: float = 15.0) -> McpInitializeResult:
        req = JsonRpcRequest(
            id=self.next_request_id(),
            method="initialize",
            params={
                "protocolVersion": DEFAULT_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "pytest-mcp", "version": "0.1.0"},
            },
        )
        resp = await self.send_request(req, timeout_s=timeout_s)
        if isinstance(resp, JsonRpcErrorResponse):
            raise ProtocolError(f"MCP initialize failed ({resp.error.code}): {resp.error.message}")
        init_res = McpInitializeResult.from_json(resp.result)
        await self.send_notification(JsonRpcNotification(method="notifications/initialized"))
        return init_res

    async def list_tools(self, *, timeout_s: float = 15.0) -> tuple[McpToolDefinition, ...]:
        tools: list[McpToolDefinition] = []
        cursor: str | None = None
        seen: set[str] = set()
        while True:
            params: JsonObject = {"cursor": cursor} if cursor is not None else {}
            req = JsonRpcRequest(id=self.next_request_id(), method="tools/list", params=params)
            resp = await self.send_request(req, timeout_s=timeout_s)
            if isinstance(resp, JsonRpcErrorResponse):
                raise ProtocolError(
                    f"MCP tools/list failed ({resp.error.code}): {resp.error.message}"
                )
            if not isinstance(resp.result, dict):
                raise ProtocolError("MCP tools/list result must be a JSON object")
            raw_tools = resp.result.get("tools")
            if not isinstance(raw_tools, list):
                raise ProtocolError("MCP tools/list result missing list 'tools'")
            for item in raw_tools:
                tools.append(McpToolDefinition.from_json(item))
            nxt = resp.result.get("nextCursor")
            if not isinstance(nxt, str) or not nxt or nxt in seen:
                break
            seen.add(nxt)
            cursor = nxt
        return tuple(tools)

    async def capture_snapshot(self, *, timeout_s: float = 15.0) -> McpServerSnapshot:
        init_res = await self.initialize(timeout_s=timeout_s)
        tools = await self.list_tools(timeout_s=timeout_s)
        return McpServerSnapshot(
            server_name=init_res.server_info.name,
            server_version=init_res.server_info.version,
            protocol_version=init_res.protocol_version,
            tools=tools,
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


def load_snapshot_file(path: Path | str) -> list[McpServerSnapshot]:
    """Load one or more McpServerSnapshots offline from a static JSON file.

    Supported formats:
    - Raw `tools/list` response (`{"tools": [...]}`)
    - Full snapshot (`{"server": {"name": ...}, "tools": [...], "sample_responses": ...}`)
    - Multi-server bundle (`{"servers": [...]}`)
    - JSON-RPC envelope (`{"jsonrpc": "2.0", "id": ..., "result": {"tools": [...]}}`)
    """
    file_path = Path(path)
    try:
        raw_text = file_path.read_text(encoding="utf-8")
        decoded: object = json.loads(raw_text)
    except (OSError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"Failed to read snapshot {file_path}: {exc}") from exc

    obj = ensure_json_object(decoded, field=str(file_path))

    if "servers" in obj and isinstance(obj["servers"], list):
        snapshots: list[McpServerSnapshot] = []
        for idx, entry in enumerate(obj["servers"]):
            entry_obj = ensure_json_object(entry, field=f"servers[{idx}]")
            snapshots.append(_parse_single_snapshot(entry_obj, fallback_name=f"server_{idx}"))
        return snapshots

    if "result" in obj and isinstance(obj["result"], dict):
        inner = ensure_json_object(obj["result"], field="result")
        return [_parse_single_snapshot(inner, fallback_name=file_path.stem)]

    return [_parse_single_snapshot(obj, fallback_name=file_path.stem)]


def _parse_single_snapshot(obj: JsonObject, *, fallback_name: str) -> McpServerSnapshot:
    raw_server = obj.get("server")
    if isinstance(raw_server, dict):
        name_v = raw_server.get("name")
        ver_v = raw_server.get("version")
        server_name = name_v if isinstance(name_v, str) and name_v else fallback_name
        server_version = ver_v if isinstance(ver_v, str) and ver_v else "0.0.0"
    else:
        raw_name = obj.get("server_name")
        server_name = raw_name if isinstance(raw_name, str) and raw_name else fallback_name
        server_version = "0.0.0"

    raw_proto = obj.get("protocolVersion")
    proto_ver = raw_proto if isinstance(raw_proto, str) and raw_proto else DEFAULT_PROTOCOL_VERSION

    raw_tools = obj.get("tools")
    if not isinstance(raw_tools, list):
        raise ProtocolError(f"Snapshot '{server_name}' missing list 'tools'")
    tools = tuple(McpToolDefinition.from_json(item) for item in raw_tools)

    sample_responses: dict[str, tuple[JsonValue, ...]] = {}
    raw_samples = obj.get("sample_responses")
    if isinstance(raw_samples, dict):
        for tool_name, vals in raw_samples.items():
            if isinstance(vals, list):
                sample_responses[tool_name] = tuple(ensure_json_value(v) for v in vals)
            else:
                sample_responses[tool_name] = (ensure_json_value(vals),)

    return McpServerSnapshot(
        server_name=server_name,
        server_version=server_version,
        protocol_version=proto_ver,
        tools=tools,
        sample_responses=sample_responses,
    )
