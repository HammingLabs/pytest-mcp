"""Reusable offline mock MCP server harness over stdio and loopback Streamable HTTP."""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

from aiohttp import web

from pytest_mcp.protocol.jsonrpc import (
    JsonObject,
    JsonRpcErrorObject,
    JsonRpcErrorResponse,
    JsonRpcNotification,
    JsonRpcRequest,
    JsonRpcResponse,
    JsonRpcSuccessResponse,
    JsonValue,
    parse_jsonrpc_message,
    serialize_jsonrpc_message,
)
from pytest_mcp.protocol.mcp_types import DEFAULT_PROTOCOL_VERSION, McpToolDefinition


@dataclass(frozen=True, slots=True)
class HttpOverrideResponse:
    """Explicit HTTP status/headers/body override (for testing 429/500/SSE paths)."""

    status: int
    body: str
    content_type: str = "application/json"
    headers: dict[str, str] = field(default_factory=dict)


ToolHandler = Callable[[str, JsonObject], Awaitable[JsonValue]]


class MockMcpServer:
    """Deterministic in-process or subprocess MCP server supporting stdio & HTTP/SSE."""

    def __init__(
        self,
        *,
        name: str,
        version: str = "1.0.0",
        protocol_version: str = DEFAULT_PROTOCOL_VERSION,
        tools: list[McpToolDefinition] | None = None,
        use_sse: bool = False,
        stderr_banner: str | None = None,
    ) -> None:
        self.name = name
        self.version = version
        self.protocol_version = protocol_version
        self._tools: list[McpToolDefinition] = list(tools or [])
        self.use_sse = use_sse
        self.stderr_banner = stderr_banner
        self._session_id = f"sess-{uuid.uuid4().hex[:12]}"
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._http_url: str | None = None

    def get_tools(self) -> list[McpToolDefinition]:
        """Return current tool definitions (subclasses may mutate for schema drift)."""
        return list(self._tools)

    async def handle_tool_call(self, tool_name: str, arguments: JsonObject) -> JsonValue:
        """Override in subclasses to execute a specific tool."""
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps({"tool": tool_name, "arguments": arguments}, sort_keys=True),
                }
            ],
            "isError": False,
        }

    async def maybe_http_override(
        self, request: JsonRpcRequest, headers: dict[str, str]
    ) -> HttpOverrideResponse | None:
        """Override in subclasses to return raw HTTP errors (e.g. HTTP 429)."""
        _ = (request, headers)
        return None

    async def handle_request(self, request: JsonRpcRequest) -> JsonRpcResponse:
        """Dispatch a JSON-RPC 2.0 MCP request."""
        if request.method == "initialize":
            return JsonRpcSuccessResponse(
                id=request.id,
                result={
                    "protocolVersion": self.protocol_version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": self.name, "version": self.version},
                },
            )
        if request.method == "tools/list":
            return JsonRpcSuccessResponse(
                id=request.id,
                result={"tools": [tool.to_dict() for tool in self.get_tools()]},
            )
        if request.method == "tools/call":
            params = request.params if isinstance(request.params, dict) else {}
            tool_name = params.get("name")
            if not isinstance(tool_name, str) or not tool_name:
                return JsonRpcErrorResponse(
                    id=request.id,
                    error=JsonRpcErrorObject(
                        code=-32602, message="Invalid params: missing tool 'name'"
                    ),
                )
            raw_args = params.get("arguments")
            arguments: JsonObject = raw_args if isinstance(raw_args, dict) else {}
            try:
                result = await self.handle_tool_call(tool_name, arguments)
            except JsonRpcCallFailure as exc:
                return JsonRpcErrorResponse(
                    id=request.id,
                    error=JsonRpcErrorObject(code=exc.code, message=exc.message, data=exc.data),
                )
            return JsonRpcSuccessResponse(id=request.id, result=result)
        if request.method == "ping":
            return JsonRpcSuccessResponse(id=request.id, result={})
        return JsonRpcErrorResponse(
            id=request.id,
            error=JsonRpcErrorObject(code=-32601, message=f"Method not found: {request.method}"),
        )

    async def serve_stdio(self) -> None:
        """Serve newline-delimited JSON-RPC 2.0 on stdin/stdout until EOF."""
        if self.stderr_banner:
            sys.stderr.write(self.stderr_banner.rstrip("\n") + "\n")
            sys.stderr.flush()

        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader(limit=16 * 1024 * 1024)
        protocol = asyncio.StreamReaderProtocol(reader)
        await loop.connect_read_pipe(lambda: protocol, sys.stdin)

        while True:
            raw = await reader.readline()
            if not raw:
                break
            line = raw.strip()
            if not line:
                continue
            msg = parse_jsonrpc_message(line)
            if isinstance(msg, JsonRpcNotification):
                continue
            if isinstance(msg, JsonRpcRequest):
                resp = await self.handle_request(msg)
                sys.stdout.write(serialize_jsonrpc_message(resp) + "\n")
                sys.stdout.flush()

    async def start_http(self, host: str = "127.0.0.1", port: int = 0) -> str:
        """Start an aiohttp loopback Streamable HTTP server and return its MCP endpoint URL."""
        app = web.Application()
        app.router.add_post("/mcp", self._http_post_handler)
        app.router.add_delete("/mcp", self._http_delete_handler)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, host=host, port=port)
        await self._site.start()
        sockets_obj: object = (
            getattr(self._site._server, "sockets", None) if self._site._server is not None else None
        )
        if not isinstance(sockets_obj, list | tuple) or not sockets_obj:
            raise RuntimeError("MockMcpServer failed to bind loopback HTTP socket")
        bound_port = int(sockets_obj[0].getsockname()[1])
        self._http_url = f"http://{host}:{bound_port}/mcp"
        return self._http_url

    async def stop_http(self) -> None:
        """Stop the loopback aiohttp server cleanly."""
        if self._runner is not None:
            await self._runner.cleanup()
        self._runner = None
        self._site = None
        self._http_url = None

    @property
    def http_url(self) -> str:
        if self._http_url is None:
            raise RuntimeError("HTTP server is not started")
        return self._http_url

    async def _http_post_handler(self, request: web.Request) -> web.Response:
        body_bytes = await request.read()
        msg = parse_jsonrpc_message(body_bytes)
        if isinstance(msg, JsonRpcNotification):
            return web.Response(status=202, headers={"Mcp-Session-Id": self._session_id})
        if not isinstance(msg, JsonRpcRequest):
            return web.Response(status=400, text="Expected JSON-RPC request")

        req_headers = {k.lower(): v for k, v in request.headers.items()}
        override = await self.maybe_http_override(msg, req_headers)
        if override is not None:
            headers = {"Mcp-Session-Id": self._session_id, **override.headers}
            return web.Response(
                status=override.status,
                text=override.body,
                content_type=override.content_type,
                headers=headers,
            )

        resp = await self.handle_request(msg)
        payload = serialize_jsonrpc_message(resp)
        if self.use_sse:
            sse_body = f"event: message\ndata: {payload}\n\n"
            return web.Response(
                status=200,
                text=sse_body,
                content_type="text/event-stream",
                headers={"Mcp-Session-Id": self._session_id},
            )
        return web.Response(
            status=200,
            text=payload,
            content_type="application/json",
            headers={"Mcp-Session-Id": self._session_id},
        )

    async def _http_delete_handler(self, _request: web.Request) -> web.Response:
        return web.Response(status=200)


class JsonRpcCallFailure(Exception):
    """Raised by mock tool handlers to emit a JSON-RPC error response."""

    def __init__(self, code: int, message: str, data: JsonValue | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class ServerFactory(Protocol):
    """Protocol for mock server builder callables."""

    def __call__(self) -> MockMcpServer: ...


def run_cli_server(factory: ServerFactory) -> None:
    """Entrypoint helper for `python -m tests.fixtures.servers.<name>`."""
    server = factory()
    asyncio.run(server.serve_stdio())
