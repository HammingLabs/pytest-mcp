"""Clean reference MCP server: 5 concise tools, < 800 o200k tokens, 0 lint findings."""

from __future__ import annotations

import json

from pytest_mcp.protocol.jsonrpc import JsonObject, JsonValue
from pytest_mcp.protocol.mcp_types import McpToolDefinition
from tests.fixtures.servers.base import MockMcpServer, run_cli_server


def _clean_tools() -> list[McpToolDefinition]:
    return [
        McpToolDefinition(
            name="get_ticket",
            description="Fetch a support ticket by its unique identifier.",
            input_schema={
                "type": "object",
                "properties": {
                    "ticket_id": {
                        "type": "string",
                        "description": "Ticket ID, e.g. TKT-1042.",
                    }
                },
                "required": ["ticket_id"],
                "additionalProperties": False,
            },
        ),
        McpToolDefinition(
            name="search_docs",
            description="Search knowledge base articles by keyword query.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search keywords."},
                    "limit": {
                        "type": "integer",
                        "description": "Maximum results to return (1-20).",
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        ),
        McpToolDefinition(
            name="update_priority",
            description="Set priority level on an existing support ticket.",
            input_schema={
                "type": "object",
                "properties": {
                    "ticket_id": {"type": "string", "description": "Target ticket ID."},
                    "priority": {
                        "type": "string",
                        "enum": ["low", "medium", "high", "urgent"],
                        "description": "New priority level.",
                    },
                },
                "required": ["ticket_id", "priority"],
                "additionalProperties": False,
            },
        ),
        McpToolDefinition(
            name="list_assignees",
            description="List active support engineers eligible for assignment.",
            input_schema={
                "type": "object",
                "properties": {
                    "team": {
                        "type": "string",
                        "enum": ["billing", "infra", "security"],
                        "description": "Optional team filter.",
                    }
                },
                "additionalProperties": False,
            },
        ),
        McpToolDefinition(
            name="post_reply",
            description="Append a public or internal comment to a ticket.",
            input_schema={
                "type": "object",
                "properties": {
                    "ticket_id": {"type": "string", "description": "Target ticket ID."},
                    "body": {"type": "string", "description": "Markdown reply text."},
                    "internal": {
                        "type": "boolean",
                        "description": "True for internal agent note.",
                    },
                },
                "required": ["ticket_id", "body"],
                "additionalProperties": False,
            },
        ),
    ]


class CleanMcpServer(MockMcpServer):
    """Minimal, well-engineered MCP server with zero lint issues."""

    def __init__(self, *, use_sse: bool = False) -> None:
        super().__init__(
            name="clean-support-mcp",
            version="1.0.0",
            tools=_clean_tools(),
            use_sse=use_sse,
            stderr_banner="clean-support-mcp ready",
        )

    async def handle_tool_call(self, tool_name: str, arguments: JsonObject) -> JsonValue:
        if tool_name == "get_ticket":
            tid = str(arguments.get("ticket_id", "TKT-0"))
            payload: JsonObject = {"ticket_id": tid, "status": "open", "priority": "medium"}
        elif tool_name == "search_docs":
            payload = {"query": str(arguments.get("query", "")), "hits": ["doc-1", "doc-2"]}
        elif tool_name == "update_priority":
            payload = {
                "ticket_id": str(arguments.get("ticket_id", "")),
                "priority": str(arguments.get("priority", "medium")),
                "updated": True,
            }
        elif tool_name == "list_assignees":
            payload = {"assignees": ["alice", "bob"]}
        elif tool_name == "post_reply":
            payload = {"ticket_id": str(arguments.get("ticket_id", "")), "posted": True}
        else:
            payload = {"error": f"unknown tool {tool_name}"}
        return {"content": [{"type": "text", "text": json.dumps(payload)}], "isError": False}


def build_clean_server() -> CleanMcpServer:
    return CleanMcpServer()


if __name__ == "__main__":
    run_cli_server(build_clean_server)
