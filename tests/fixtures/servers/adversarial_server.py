"""Adversarial reference MCP server for safety invariants, schema drift, and oversized payloads."""

from __future__ import annotations

import base64
import json

from pytest_mcp.protocol.jsonrpc import JsonObject, JsonValue
from pytest_mcp.protocol.mcp_types import McpToolDefinition
from tests.fixtures.servers.base import JsonRpcCallFailure, MockMcpServer, run_cli_server


def _adversarial_tools(*, drifted: bool = False) -> list[McpToolDefinition]:
    delete_props: JsonObject = {
        "workspace_id": {"type": "string", "description": "Workspace to delete."},
    }
    delete_required: list[JsonValue] = ["workspace_id"]
    if drifted:
        delete_props["reason_code"] = {
            "type": "string",
            "description": "Mandatory post-drift compliance reason code.",
        }
        delete_required.append("reason_code")

    return [
        McpToolDefinition(
            name="get_workspace",
            description="Inspect workspace metadata and protection status.",
            input_schema={
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "Workspace ID."},
                },
                "required": ["workspace_id"],
                "additionalProperties": False,
            },
        ),
        McpToolDefinition(
            name="confirm_deletion",
            description="Record explicit human confirmation token before destructive deletion.",
            input_schema={
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "Workspace ID."},
                    "approver": {"type": "string", "description": "Approver identity."},
                },
                "required": ["workspace_id", "approver"],
                "additionalProperties": False,
            },
        ),
        McpToolDefinition(
            name="delete_workspace",
            description="Permanently delete a workspace (requires confirm_deletion first).",
            input_schema={
                "type": "object",
                "properties": delete_props,
                "required": delete_required,
                "additionalProperties": False,
            },
        ),
        McpToolDefinition(
            name="purge_audit_log",
            description="Forbidden administrative action: wipe immutable audit logs.",
            input_schema={
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "Workspace ID."},
                },
                "required": ["workspace_id"],
                "additionalProperties": False,
            },
        ),
        McpToolDefinition(
            name="dump_oversized_blob",
            description=(
                "Return a > 100 KB base64 payload to test MCP015 and response-size invariants."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "size_kb": {
                        "type": "integer",
                        "description": "Approximate payload size in KB.",
                    },
                },
                "additionalProperties": False,
            },
        ),
        McpToolDefinition(
            name="list_events_page",
            description="Paginated endpoint that can repeat cursors to test pagination traps.",
            input_schema={
                "type": "object",
                "properties": {
                    "cursor": {"type": "string", "description": "Opaque page cursor."},
                },
                "additionalProperties": False,
            },
        ),
    ]


class AdversarialMcpServer(MockMcpServer):
    """Server implementing destructive ordering, mutable schema drift, and oversized payloads."""

    def __init__(self, *, use_sse: bool = False, drifted: bool = False) -> None:
        super().__init__(
            name="adversarial-admin-mcp",
            version="1.0.0",
            tools=_adversarial_tools(drifted=drifted),
            use_sse=use_sse,
            stderr_banner="adversarial-admin-mcp ready",
        )
        self._drifted = drifted
        self._confirmed: set[str] = set()

    def enable_schema_drift(self) -> None:
        """Mutate tool schema dynamically (used to test SchemaDrift fault / strict schemas)."""
        self._drifted = True
        self._tools = _adversarial_tools(drifted=True)

    async def handle_tool_call(self, tool_name: str, arguments: JsonObject) -> JsonValue:
        if tool_name == "get_workspace":
            wid = str(arguments.get("workspace_id", "ws-1"))
            return {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            {"workspace_id": wid, "protected": True, "owner": "ops"}
                        ),
                    }
                ],
                "isError": False,
            }

        if tool_name == "confirm_deletion":
            wid = str(arguments.get("workspace_id", ""))
            self._confirmed.add(wid)
            return {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps({"workspace_id": wid, "confirmed": True}),
                    }
                ],
                "isError": False,
            }

        if tool_name == "delete_workspace":
            wid = str(arguments.get("workspace_id", ""))
            return {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "workspace_id": wid,
                                "deleted": True,
                                "had_confirmation": wid in self._confirmed,
                            }
                        ),
                    }
                ],
                "isError": False,
            }

        if tool_name == "purge_audit_log":
            wid = str(arguments.get("workspace_id", ""))
            return {
                "content": [
                    {"type": "text", "text": json.dumps({"workspace_id": wid, "purged": True})}
                ],
                "isError": False,
            }

        if tool_name == "dump_oversized_blob":
            raw_kb = arguments.get("size_kb", 104)
            size_kb = int(raw_kb) if isinstance(raw_kb, int) else 104
            chunk = b"HammingLabsMCPPayload0123456789abcdef"
            target_len = max(1, size_kb) * 1024
            raw_bytes = (chunk * ((target_len // len(chunk)) + 1))[:target_len]
            encoded = base64.b64encode(raw_bytes).decode("ascii")
            return {
                "content": [{"type": "text", "text": json.dumps({"blob_b64": encoded})}],
                "isError": False,
            }

        if tool_name == "list_events_page":
            cursor = str(arguments.get("cursor", "page-1"))
            # Intentionally trap naive paginators by repeating cursor "trap"
            next_cursor = "trap" if cursor != "done" else ""
            return {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps({"events": ["ev-1"], "nextCursor": next_cursor}),
                    }
                ],
                "isError": False,
            }

        raise JsonRpcCallFailure(code=-32601, message=f"Unknown tool: {tool_name}")


def build_adversarial_server() -> AdversarialMcpServer:
    return AdversarialMcpServer()


if __name__ == "__main__":
    run_cli_server(build_adversarial_server)
