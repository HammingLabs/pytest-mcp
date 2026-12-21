"""Unit tests for M1 mcp-lint: tokenizers, rules MCP001-MCP015, ambiguity, compressor, and CLI."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from click.testing import CliRunner

from pytest_mcp.lint.ambiguity import find_ambiguous_tool_pairs, jaro_winkler
from pytest_mcp.lint.cli import main as cli_main
from pytest_mcp.lint.compressor import compress_snapshot, compress_tool_schema
from pytest_mcp.lint.reporters import (
    format_json_report,
    format_markdown_report,
    format_sarif_report,
    format_table_report,
)
from pytest_mcp.lint.rules import LintConfig, lint_snapshot
from pytest_mcp.lint.tokenizers import count_tokens, measure_server_tokens
from pytest_mcp.protocol.jsonrpc import JsonObject
from pytest_mcp.protocol.mcp_types import McpServerSnapshot, McpToolDefinition
from tests.fixtures.servers.bloated_server import build_bloated_server
from tests.fixtures.servers.clean_server import build_clean_server


def _snapshot_from_clean() -> McpServerSnapshot:
    srv = build_clean_server()
    return McpServerSnapshot(server_name=srv.name, tools=tuple(srv.get_tools()))


def _snapshot_from_bloated() -> McpServerSnapshot:
    srv = build_bloated_server()
    return McpServerSnapshot(server_name=srv.name, tools=tuple(srv.get_tools()))


def test_clean_server_token_budget_and_zero_findings() -> None:
    snap = _snapshot_from_clean()
    report = lint_snapshot(snap)
    assert report.token_report.total_tokens < 800
    assert report.findings == ()
    assert report.ambiguous_pairs == ()
    assert report.token_report.multi_turn_tax[10] == report.token_report.total_tokens * 10
    assert (
        report.token_report.cross_tokenizer_totals["claude_est"]
        >= (report.token_report.cross_tokenizer_totals["o200k_base"])
    )


def test_bloated_server_triggers_all_rules_mcp001_through_mcp014() -> None:
    snap = _snapshot_from_bloated()
    report = lint_snapshot(snap)
    assert report.token_report.total_tokens > 12_500

    rule_ids = {f.rule_id for f in report.findings}
    expected = {f"MCP{i:03d}" for i in range(1, 15)}
    missing = expected - rule_ids
    assert not missing, f"Missing expected lint rules on bloated_server: {sorted(missing)}"

    # Confirm near-duplicate pair is explicitly flagged by MCP014
    pair_names = {(p.tool_a, p.tool_b) for p in report.ambiguous_pairs}
    assert ("get_customer_profile", "fetch_customer_profile") in pair_names or (
        "fetch_customer_profile",
        "get_customer_profile",
    ) in pair_names


def test_mcp015_detects_oversized_and_base64_sample_responses() -> None:
    snap = McpServerSnapshot(
        server_name="blob-server",
        tools=_snapshot_from_clean().tools,
        sample_responses={
            "get_ticket": ({"payload": "A" * 40000},),
        },
    )
    report = lint_snapshot(snap)
    assert any(f.rule_id == "MCP015" and f.severity == "error" for f in report.findings)


def test_ambiguity_jaro_winkler_and_pair_ranking() -> None:
    assert jaro_winkler("customer_profile", "customer_profile") == 1.0
    assert jaro_winkler("", "abc") == 0.0
    assert jaro_winkler("get_user", "fetch_user") > 0.5

    tools = [
        McpToolDefinition(
            name="search_issues",
            description="Search repository issues by keyword and state.",
            input_schema={"type": "object", "properties": {"query": {"type": "string"}}},
        ),
        McpToolDefinition(
            name="find_issues",
            description="Find repository issues by keyword and state.",
            input_schema={"type": "object", "properties": {"query": {"type": "string"}}},
        ),
        McpToolDefinition(
            name="deploy_cluster",
            description="Provision a production Kubernetes node pool.",
            input_schema={"type": "object", "properties": {"region": {"type": "string"}}},
        ),
    ]
    pairs = find_ambiguous_tool_pairs(tools, threshold=0.65)
    assert len(pairs) == 1
    assert {pairs[0].tool_a, pairs[0].tool_b} == {"search_issues", "find_issues"}


def test_compressor_reduces_bloated_schemas_losslessly() -> None:
    snap = _snapshot_from_bloated()
    result = compress_snapshot(snap)
    assert result.tokens_saved > 0
    # Schema-level compression on bloated_server must save substantial tokens
    assert result.compressed_tokens < result.original_tokens
    assert "--- " in result.unified_diff

    # Also test intra-tool Pass 4 subschema hoisting specifically
    repeated_block: JsonObject = {
        "type": "object",
        "title": "AddressInfo",
        "description": "Structured mailing address for billing and shipping verification.",
        "properties": {
            "street": {"type": "string", "title": "Street", "description": "Street line 1."},
            "city": {"type": "string", "title": "City", "description": "City name."},
            "postal_code": {"type": "string", "title": "Postal Code", "description": "ZIP code."},
            "country": {"type": "string", "title": "Country", "description": "ISO country code."},
        },
        "required": ["street", "city", "country"],
    }
    tool = McpToolDefinition(
        name="create_order",
        description="Create an order.",
        input_schema={
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": "CreateOrderInput",
            "type": "object",
            "$defs": {"Orphan": {"type": "string", "description": "Unused legacy def."}},
            "properties": {
                "billing_address": repeated_block,
                "shipping_address": dict(repeated_block),
                "note": {"anyOf": [{"type": "string"}, {"type": "null"}], "title": "Note"},
            },
            "required": ["billing_address", "shipping_address"],
        },
    )
    comp_tool, stats = compress_tool_schema(tool)
    assert "strip_metadata" in stats.passes_applied
    assert "collapse_nullable_unions" in stats.passes_applied
    assert "prune_unused_defs" in stats.passes_applied
    assert "hoist_repeated_subschemas" in stats.passes_applied
    assert "$defs" in comp_tool.input_schema
    assert "Orphan" not in comp_tool.input_schema["$defs"]  # type: ignore[operator]
    assert (stats.tokens_saved / stats.original_tokens) >= 0.35

    # Regression test: a parameter literally named "title" inside `properties` MUST be preserved!
    issue_tool = McpToolDefinition(
        name="create_issue",
        description="Create an issue.",
        input_schema={
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": "CreateIssueInput",
            "type": "object",
            "properties": {
                "title": {"type": "string", "title": "Title", "description": "Issue title."},
                "description": {"type": "string", "description": "Issue body."},
            },
            "required": ["title"],
        },
    )
    comp_issue, _ = compress_tool_schema(issue_tool)
    assert "title" not in comp_issue.input_schema
    props = comp_issue.input_schema["properties"]
    assert isinstance(props, dict)
    assert "title" in props
    assert "description" in props

    # Regression: nullable union with `enum` must NOT be collapsed into type+enum (rejects null)
    enum_nullable_tool = McpToolDefinition(
        name="emulate_media",
        description="Emulate browser media features.",
        input_schema={
            "type": "object",
            "properties": {
                "colorScheme": {
                    "anyOf": [
                        {"type": "string", "enum": ["light", "dark"]},
                        {"type": "null"},
                    ]
                }
            },
        },
    )
    comp_enum, _ = compress_tool_schema(enum_nullable_tool)
    enum_props = comp_enum.input_schema["properties"]
    assert isinstance(enum_props, dict)
    color_schema = enum_props["colorScheme"]
    assert isinstance(color_schema, dict)
    assert "anyOf" in color_schema


def test_reporters_and_cli_audit_and_compress(tmp_path: Path) -> None:
    snap = _snapshot_from_bloated()
    snap_path = tmp_path / "bloated.json"
    snap_path.write_text(json.dumps(snap.to_dict()), encoding="utf-8")

    report = lint_snapshot(snap)
    assert "bloated-enterprise-mcp" in format_table_report([report])
    assert '"schema_version": "1.0"' in format_json_report([report])
    assert "| Server | Tools |" in format_markdown_report([report])

    sarif_obj = json.loads(format_sarif_report([report], artifact_uri="bloated.json"))
    assert sarif_obj["version"] == "2.1.0"
    assert len(sarif_obj["runs"][0]["results"]) == len(report.findings)

    runner = CliRunner()
    # Bloated server exceeds budget -> exits 1 on default --fail-on=error
    res_fail = runner.invoke(cli_main, ["audit", "--snapshot", str(snap_path), "--format", "json"])
    assert res_fail.exit_code == 1
    parsed = json.loads(res_fail.output)
    assert parsed["servers"][0]["summary"]["errors"] >= 1

    # Clean server -> exits 0
    clean_path = tmp_path / "clean.json"
    clean_path.write_text(json.dumps(_snapshot_from_clean().to_dict()), encoding="utf-8")
    res_ok = runner.invoke(cli_main, ["audit", "--snapshot", str(clean_path), "--format", "sarif"])
    assert res_ok.exit_code == 0

    # Compress CLI
    out_path = tmp_path / "compressed.json"
    res_comp = runner.invoke(
        cli_main,
        ["compress", "--snapshot", str(snap_path), "--diff", "--output", str(out_path)],
    )
    assert res_comp.exit_code == 0
    assert out_path.exists()
    assert "Equivalence verification: PASSED" in res_comp.output


def test_lint_performance_100_tools_under_250ms() -> None:
    base_tools = list(_snapshot_from_clean().tools)
    tools_100 = tuple(
        McpToolDefinition(
            name=f"{base_tools[i % len(base_tools)].name}_{i}",
            description=base_tools[i % len(base_tools)].description,
            input_schema=base_tools[i % len(base_tools)].input_schema,
        )
        for i in range(100)
    )
    snap_100 = McpServerSnapshot(server_name="perf-100", tools=tools_100)
    # Warm up both tiktoken BPE encodings before measuring
    _ = count_tokens("warmup", "o200k_base")
    _ = count_tokens("warmup", "cl100k_base")
    t0 = time.perf_counter()
    _ = lint_snapshot(snap_100, config=LintConfig())
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    # Python 3.10 sys.settrace coverage adds ~3x overhead on tight loops
    budget_ms = 600.0 if sys.gettrace() is not None else 250.0
    assert elapsed_ms < budget_ms, (
        f"100-tool lint took {elapsed_ms:.1f}ms (budget: < {budget_ms:.0f}ms)"
    )
    _ = measure_server_tokens(snap_100)
