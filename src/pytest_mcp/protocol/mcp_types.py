"""Typed MCP protocol models (2024-11-05 & 2025-03-26) and transport protocol."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from pytest_mcp.errors import ProtocolError
from pytest_mcp.protocol.jsonrpc import (
    JsonObject,
    JsonRpcNotification,
    JsonRpcRequest,
    JsonRpcResponse,
    JsonValue,
    ensure_json_object,
)

SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = ("2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION: str = "2025-03-26"


@dataclass(frozen=True, slots=True)
class McpServerInfo:
    """Server identity returned in MCP initialize response."""

    name: str
    version: str = "0.0.0"

    def to_dict(self) -> JsonObject:
        return {"name": self.name, "version": self.version}


@dataclass(frozen=True, slots=True)
class McpInitializeResult:
    """Normalized MCP initialize result."""

    protocol_version: str
    server_info: McpServerInfo
    capabilities: JsonObject = field(default_factory=dict)

    @classmethod
    def from_json(cls, result: JsonValue) -> McpInitializeResult:
        obj = ensure_json_object(result, field="initialize.result")
        proto = obj.get("protocolVersion")
        if not isinstance(proto, str) or not proto:
            raise ProtocolError("initialize result missing string 'protocolVersion'")
        raw_info = obj.get("serverInfo")
        if isinstance(raw_info, dict):
            name_val = raw_info.get("name")
            ver_val = raw_info.get("version")
            name = name_val if isinstance(name_val, str) and name_val else "unknown-server"
            version = ver_val if isinstance(ver_val, str) and ver_val else "0.0.0"
        else:
            name, version = "unknown-server", "0.0.0"
        raw_caps = obj.get("capabilities")
        caps: JsonObject = raw_caps if isinstance(raw_caps, dict) else {}
        return cls(
            protocol_version=proto,
            server_info=McpServerInfo(name=name, version=version),
            capabilities=caps,
        )


@dataclass(frozen=True, slots=True)
class McpToolDefinition:
    """Canonical representation of an MCP tool from tools/list."""

    name: str
    description: str | None
    input_schema: JsonObject
    annotations: JsonObject | None = None

    @classmethod
    def from_json(cls, raw: JsonValue) -> McpToolDefinition:
        obj = ensure_json_object(raw, field="tool")
        name = obj.get("name")
        if not isinstance(name, str) or not name:
            raise ProtocolError("MCP tool definition missing non-empty string 'name'")
        raw_desc = obj.get("description")
        desc = raw_desc if isinstance(raw_desc, str) else None
        raw_schema = obj.get("inputSchema")
        if raw_schema is None:
            raw_schema = obj.get("input_schema")
        schema: JsonObject = (
            ensure_json_object(raw_schema, field=f"tool[{name}].inputSchema")
            if raw_schema is not None
            else {"type": "object", "properties": {}}
        )
        raw_ann = obj.get("annotations")
        annotations = (
            ensure_json_object(raw_ann, field=f"tool[{name}].annotations")
            if raw_ann is not None
            else None
        )
        return cls(name=name, description=desc, input_schema=schema, annotations=annotations)

    def to_dict(self) -> JsonObject:
        out: JsonObject = {"name": self.name}
        if self.description is not None:
            out["description"] = self.description
        out["inputSchema"] = self.input_schema
        if self.annotations is not None:
            out["annotations"] = self.annotations
        return out


@dataclass(frozen=True, slots=True)
class McpContentBlock:
    """Single content item inside a tools/call result."""

    type: str
    text: str | None = None
    data: str | None = None
    mime_type: str | None = None

    @classmethod
    def from_json(cls, raw: JsonValue) -> McpContentBlock:
        obj = ensure_json_object(raw, field="content_block")
        ctype = obj.get("type")
        if not isinstance(ctype, str) or not ctype:
            raise ProtocolError("MCP content block missing string 'type'")
        text = obj.get("text")
        data = obj.get("data")
        mime = obj.get("mimeType")
        return cls(
            type=ctype,
            text=text if isinstance(text, str) else None,
            data=data if isinstance(data, str) else None,
            mime_type=mime if isinstance(mime, str) else None,
        )

    def to_dict(self) -> JsonObject:
        out: JsonObject = {"type": self.type}
        if self.text is not None:
            out["text"] = self.text
        if self.data is not None:
            out["data"] = self.data
        if self.mime_type is not None:
            out["mimeType"] = self.mime_type
        return out


@dataclass(frozen=True, slots=True)
class McpToolCallResult:
    """Normalized response payload of MCP tools/call."""

    content: tuple[McpContentBlock, ...]
    is_error: bool = False

    @classmethod
    def from_json(cls, result: JsonValue) -> McpToolCallResult:
        obj = ensure_json_object(result, field="tools/call.result")
        raw_content = obj.get("content")
        if not isinstance(raw_content, list):
            raise ProtocolError("tools/call result missing list 'content'")
        blocks = tuple(McpContentBlock.from_json(item) for item in raw_content)
        raw_err = obj.get("isError", False)
        is_err = bool(raw_err) if isinstance(raw_err, bool) else False
        return cls(content=blocks, is_error=is_err)


@dataclass(frozen=True, slots=True)
class McpServerSnapshot:
    """Normalized tool manifest for one MCP server (live or offline snapshot)."""

    server_name: str
    tools: tuple[McpToolDefinition, ...]
    server_version: str = "0.0.0"
    protocol_version: str = DEFAULT_PROTOCOL_VERSION
    sample_responses: dict[str, tuple[JsonValue, ...]] = field(default_factory=dict)

    def to_dict(self) -> JsonObject:
        out: JsonObject = {
            "server": {"name": self.server_name, "version": self.server_version},
            "protocolVersion": self.protocol_version,
            "tools": [tool.to_dict() for tool in self.tools],
        }
        if self.sample_responses:
            out["sample_responses"] = {k: list(v) for k, v in self.sample_responses.items()}
        return out


@runtime_checkable
class McpTransport(Protocol):
    """Uniform async transport interface over stdio, Streamable HTTP/SSE, and replay."""

    async def start(self) -> None:
        """Open transport connection or start subprocess."""
        ...

    async def send_request(
        self, request: JsonRpcRequest, *, timeout_s: float = 30.0
    ) -> JsonRpcResponse:
        """Send a JSON-RPC 2.0 request and return its matching response."""
        ...

    async def send_notification(self, notification: JsonRpcNotification) -> None:
        """Send a one-way JSON-RPC 2.0 notification."""
        ...

    async def close(self) -> None:
        """Release all sockets/subprocesses deterministically."""
        ...
