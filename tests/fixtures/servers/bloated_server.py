"""Bloated reference MCP server: 28 tools, > 12,500 o200k tokens, plants MCP001-MCP014."""

from __future__ import annotations

import copy
import json

from pytest_mcp.protocol.jsonrpc import JsonObject, JsonValue
from pytest_mcp.protocol.mcp_types import McpToolDefinition
from tests.fixtures.servers.base import MockMcpServer, run_cli_server


def _duplicated_audit_filter_schema() -> JsonObject:
    """~105-token reusable filter block intentionally duplicated verbatim across tools (MCP012)."""
    return {
        "type": "object",
        "title": "AuditFilterCriteria",
        "description": (
            "Filter criteria used to narrow audit queries by workspace, actor, and window."
        ),
        "properties": {
            "workspace_id": {
                "type": "string",
                "title": "Workspace Id",
                "description": "Unique workspace identifier scoped to the tenant organization.",
            },
            "actor_email": {
                "type": "string",
                "title": "Actor Email",
                "description": (
                    "Email address of the user or service account who triggered the action."
                ),
            },
            "since_iso": {
                "type": "string",
                "title": "Since Iso",
                "description": "Inclusive ISO-8601 UTC start timestamp for the audit scan window.",
            },
            "until_iso": {
                "type": "string",
                "title": "Until Iso",
                "description": "Exclusive ISO-8601 UTC end timestamp for the audit scan window.",
            },
            "include_system_events": {
                "type": "boolean",
                "title": "Include System Events",
                "description": (
                    "Include automated control-plane background jobs alongside human actions."
                ),
            },
        },
        "required": ["workspace_id"],
    }


def _duplicated_pagination_schema() -> JsonObject:
    """~85-token pagination block duplicated verbatim across tools (MCP012)."""
    return {
        "type": "object",
        "title": "PaginationOptions",
        "description": "Cursor pagination and sort ordering parameters for list operations.",
        "properties": {
            "page_size": {
                "type": "integer",
                "title": "Page Size",
                "description": "Maximum number of records returned in a single page response.",
            },
            "cursor": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "title": "Cursor",
                "description": "Opaque continuation cursor from the previous page response.",
            },
            "sort_direction": {
                "type": "string",
                "title": "Sort Direction",
                "description": "Ordering direction: one of asc, desc, ascending, descending.",
            },
        },
    }


def _verbose_prose(domain: str) -> str:
    """~260-token verbose markdown description triggering MCP007 & MCP002."""
    return (
        f"Comprehensive enterprise {domain} orchestration tool for inspecting, reconciling, "
        f"auditing, and synchronizing multi-region {domain} records across primary and replica "
        "clusters. Use this endpoint whenever an autonomous agent needs complete historical "
        "lineage, compliance metadata, rate-limit diagnostics, soft-deleted tombstones, or "
        "cross-tenant correlation identifiers before proposing a remediation plan.\n\n"
        "### Detailed Behavioral Notes\n"
        "- Always supply a valid workspace identifier and verify tenant isolation policies "
        "before invoking downstream write mutations or exporting aggregated summaries.\n"
        "- When filtering by timestamps, format every boundary strictly as UTC RFC-3339 "
        "strings so server-side partition pruning avoids full-table scans.\n"
        "- If the remote shard returns partial results during an active leader election, "
        "inspect the diagnostic envelope, preserve the continuation cursor, and retry using "
        "bounded exponential backoff with jitter.\n\n"
        "### Example Usage\n"
        "```json\n"
        '{"workspace_id": "ws_prod_01", "mode": "detailed", "include_archived": false, '
        '"fields": ["id", "status", "owner", "updated_at", "checksum", "region"]}\n'
        "```\n"
        "Do not confuse this operation with legacy v1 batch exporters; this v2 schema preserves "
        "full nested audit trails, deprecation headers, and secondary index hints for compliance "
        "reviewers and automated incident postmortems."
    )


def _deep_nested_schema() -> JsonObject:
    """Depth-6 nested schema triggering MCP004 (> 4 levels)."""
    gpu_leaf: JsonObject = {
        "type": "string",
        "title": "Gpu Mode",
        "description": "One of shared, dedicated, mig.",
    }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "DeepConfigInput",
        "type": "object",
        "properties": {
            "organization": {
                "type": "object",
                "title": "Organization",
                "properties": {
                    "division": {
                        "type": "object",
                        "title": "Division",
                        "properties": {
                            "cluster": {
                                "type": "object",
                                "title": "Cluster",
                                "properties": {
                                    "node_pool": {
                                        "type": "object",
                                        "title": "Node Pool",
                                        "properties": {
                                            "runtime": {
                                                "type": "object",
                                                "title": "Runtime",
                                                "properties": {"gpu_mode": gpu_leaf},
                                            }
                                        },
                                    }
                                },
                            }
                        },
                    }
                },
            }
        },
        "required": ["organization"],
    }


def _bloated_tools() -> list[McpToolDefinition]:
    tools: list[McpToolDefinition] = []

    # 1. Near-duplicate pair A (MCP014) + verbose prose (MCP007) + Pydantic nullable anyOf (MCP006)
    tools.append(
        McpToolDefinition(
            name="get_customer_profile",
            description=(
                "Retrieve a customer profile record including billing tier, contact email, "
                "workspace membership, and account status for a given customer identifier."
            ),
            input_schema={
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "title": "GetCustomerProfileInput",
                "type": "object",
                "properties": {
                    "customer_id": {
                        "type": "string",
                        "title": "Customer Id",
                        "description": "Customer unique ID.",
                    },
                    "include_billing": {
                        "anyOf": [{"type": "boolean"}, {"type": "null"}],
                        "title": "Include Billing",
                        "description": "Include billing tier summary.",
                    },
                    "filter": _duplicated_audit_filter_schema(),
                    "pagination": _duplicated_pagination_schema(),
                },
                "required": ["customer_id"],
            },
        )
    )

    # 2. Near-duplicate pair B (MCP014)
    tools.append(
        McpToolDefinition(
            name="fetch_customer_profile",
            description=(
                "Fetch a customer profile record including billing tier, contact email, "
                "workspace membership, and account status by customer identifier."
            ),
            input_schema={
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "title": "FetchCustomerProfileInput",
                "type": "object",
                "properties": {
                    "customer_id": {
                        "type": "string",
                        "title": "Customer Id",
                        "description": "Customer unique ID.",
                    },
                    "include_billing": {
                        "anyOf": [{"type": "boolean"}, {"type": "null"}],
                        "title": "Include Billing",
                        "description": "Include billing tier summary.",
                    },
                    "filter": _duplicated_audit_filter_schema(),
                    "pagination": _duplicated_pagination_schema(),
                },
                "required": ["customer_id"],
            },
        )
    )

    # 3. Deep nesting (MCP004) + wide union (MCP005) + opaque object (MCP010) + enum (MCP009)
    tools.append(
        McpToolDefinition(
            name="configure_cluster_topology",
            description=_verbose_prose("cluster topology"),
            input_schema={
                **_deep_nested_schema(),
                "properties": {
                    **_deep_nested_schema()["properties"],  # type: ignore[dict-item]
                    "routing_policy": {
                        "title": "Routing Policy",
                        "description": "Complex 5-branch union selector.",
                        "anyOf": [
                            {"type": "string"},
                            {"type": "integer"},
                            {"type": "boolean"},
                            {"type": "array", "items": {"type": "string"}},
                            {
                                "type": "object",
                                "properties": {"strategy": {"type": "string"}},
                            },
                        ],
                    },
                    "extra_metadata": {
                        "type": "object",
                        "title": "Extra Metadata",
                        "description": "Arbitrary metadata map.",
                    },
                    "deployment_tier": {
                        "type": "string",
                        "title": "Deployment Tier",
                        "description": "Must be one of dev, staging, prod, canary.",
                    },
                    "filter": _duplicated_audit_filter_schema(),
                },
            },
        )
    )

    # 4. Missing descriptions (MCP008) + invalid/redundant metadata (MCP011) + unused $defs (MCP013)
    tools.append(
        McpToolDefinition(
            name="raw_blob_sync",
            description=None,
            input_schema={
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "title": "RawBlobSyncInput",
                "type": "object",
                "$defs": {
                    "UnusedLegacyEnvelope": {
                        "type": "object",
                        "title": "UnusedLegacyEnvelope",
                        "description": "Orphaned definition kept from an older API revision.",
                        "properties": {
                            "legacy_id": {"type": "string"},
                            "checksum_sha1": {"type": "string"},
                            "payload_hex": {"type": "string"},
                        },
                    }
                },
                "properties": {
                    "bucket": {"type": "string", "title": "Bucket"},
                    "prefix": {"type": "string", "title": "Prefix"},
                    "raw_options": {"type": "object", "title": "Raw Options"},
                    "region_code": {
                        "type": "string",
                        "title": "Region Code",
                        "description": "Valid values: us-east-1, us-west-2, eu-central-1.",
                    },
                },
                "required": ["bucket", "prefix"],
            },
        )
    )

    # 5..28: 24 enterprise tools pushing server total > 12,500 o200k tokens (MCP001, MCP002, MCP003,
    # MCP006, MCP007, MCP011, MCP012) while keeping valid JSON Schema Draft 2020-12.
    domains = [
        "billing_invoice",
        "ledger_entry",
        "subscription_plan",
        "usage_meter",
        "tax_jurisdiction",
        "payout_batch",
        "refund_request",
        "credit_note",
        "incident_timeline",
        "alert_routing",
        "slo_burn_rate",
        "oncall_schedule",
        "deployment_release",
        "feature_flag",
        "secret_rotation",
        "iam_policy",
        "audit_export",
        "compliance_control",
        "webhook_delivery",
        "queue_partition",
        "warehouse_table",
        "pipeline_run",
        "model_endpoint",
        "eval_benchmark",
    ]
    for idx, domain in enumerate(domains, start=1):
        tools.append(
            McpToolDefinition(
                name=f"reconcile_{domain}_records",
                description=_verbose_prose(domain.replace("_", " ")),
                input_schema={
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "title": f"Reconcile{idx}Input",
                    "type": "object",
                    "properties": {
                        "record_id": {
                            "type": "string",
                            "title": "Record Id",
                            "description": f"Primary identifier for the {domain} entity.",
                        },
                        "dry_run": {
                            "anyOf": [{"type": "boolean"}, {"type": "null"}],
                            "title": "Dry Run",
                            "description": "Simulate reconciliation without committing mutations.",
                        },
                        "mode": {
                            "type": "string",
                            "title": "Mode",
                            "description": "Reconciliation mode; one of fast, full, verify.",
                        },
                        "filter": copy.deepcopy(_duplicated_audit_filter_schema()),
                        "pagination": copy.deepcopy(_duplicated_pagination_schema()),
                    },
                    "required": ["record_id"],
                },
            )
        )

    return tools


class BloatedMcpServer(MockMcpServer):
    """28-tool bloated enterprise MCP server designed to exercise MCP001-MCP014."""

    def __init__(self, *, use_sse: bool = False) -> None:
        super().__init__(
            name="bloated-enterprise-mcp",
            version="2.4.0",
            tools=_bloated_tools(),
            use_sse=use_sse,
            stderr_banner="bloated-enterprise-mcp ready",
        )

    async def handle_tool_call(self, tool_name: str, arguments: JsonObject) -> JsonValue:
        keys: list[JsonValue] = list(sorted(arguments))
        payload: JsonObject = {"ok": True, "tool": tool_name, "received_keys": keys}
        return {"content": [{"type": "text", "text": json.dumps(payload)}], "isError": False}


def build_bloated_server() -> BloatedMcpServer:
    return BloatedMcpServer()


if __name__ == "__main__":
    run_cli_server(build_bloated_server)
