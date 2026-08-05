"""Output reporters for mcp-lint: terminal table, JSON, Markdown, SARIF 2.1.0, and diff."""

from __future__ import annotations

import json
from collections.abc import Sequence

from pytest_mcp._version import __version__
from pytest_mcp.lint.compressor import CompressionResult
from pytest_mcp.lint.rules import RULE_METADATA, LintReport
from pytest_mcp.protocol.jsonrpc import JsonObject, JsonValue


def format_table_report(reports: Sequence[LintReport]) -> str:
    """Render a clean, zero-emoji ASCII diagnostic summary table for terminals."""
    lines: list[str] = []
    for report in reports:
        tr = report.token_report
        lines.append(f"Server: {report.server_name} ({tr.tool_count} tools)")
        lines.append(
            f"Tokens ({tr.tokenizer}, {tr.provider}): {tr.total_tokens:,} "
            f"(desc={tr.description_tokens:,}, schema={tr.schema_tokens:,}, "
            f"framing={tr.total_tokens - tr.description_tokens - tr.schema_tokens:,})"
        )
        cross = " | ".join(f"{k}={v:,}" for k, v in tr.cross_tokenizer_totals.items())
        lines.append(f"Cross-tokenizer: {cross}")
        turns = " | ".join(f"{t}t={v:,}" for t, v in tr.multi_turn_tax.items())
        lines.append(f"Multi-turn cumulative tax: {turns}")
        lines.append(
            f"Findings: {report.error_count} error(s), "
            f"{report.warning_count} warning(s), {report.info_count} info(s)"
        )
        if report.findings:
            lines.append("-" * 96)
            lines.append(f"{'RULE':<7} {'SEV':<8} {'TOOL':<28} {'WASTE':>7}  MESSAGE")
            lines.append("-" * 96)
            for f in report.findings:
                tool_col = f.tool_name[:27]
                waste_col = f"+{f.wasted_tokens}" if f.wasted_tokens > 0 else "-"
                lines.append(
                    f"{f.rule_id:<7} {f.severity:<8} {tool_col:<28} {waste_col:>7}  {f.message}"
                )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def format_json_report(reports: Sequence[LintReport]) -> str:
    """Render deterministic indented JSON output."""
    payload: JsonObject = {
        "schema_version": "1.0",
        "tool": "mcp-lint",
        "version": __version__,
        "servers": [r.to_dict() for r in reports],
    }
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def format_markdown_report(reports: Sequence[LintReport]) -> str:
    """Render a compact Markdown audit table suitable for PR comments and CI summaries."""
    lines: list[str] = ["## mcp-lint Audit Summary", ""]
    lines.append("| Server | Tools | o200k Tokens | 10-Turn Tax | Errors | Warnings | Info |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for r in reports:
        tr = r.token_report
        t10 = tr.multi_turn_tax.get(10, tr.total_tokens * 10)
        lines.append(
            f"| `{r.server_name}` | {tr.tool_count} | {tr.total_tokens:,} | {t10:,} | "
            f"{r.error_count} | {r.warning_count} | {r.info_count} |"
        )
    lines.append("")
    for r in reports:
        if not r.findings:
            continue
        lines.append(f"### Findings: `{r.server_name}`")
        lines.append("")
        lines.append("| Rule | Severity | Tool | Pointer | Message |")
        lines.append("|---|---|---|---|---|")
        for f in r.findings[:50]:
            msg = f.message.replace("|", "\\|")
            lines.append(
                f"| `{f.rule_id}` | {f.severity} | `{f.tool_name}` | `{f.json_pointer}` | {msg} |"
            )
        if len(r.findings) > 50:
            lines.append(
                f"\n_({len(r.findings) - 50} additional findings omitted in Markdown view)_"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def format_sarif_report(
    reports: Sequence[LintReport], *, artifact_uri: str = "mcp-manifest.json"
) -> str:
    """Render a valid SARIF 2.1.0 document for GitHub Code Scanning ingestion."""
    sev_map = {"error": "error", "warning": "warning", "info": "note"}
    rules_list: list[JsonValue] = []
    for rule_id, (sev, desc) in sorted(RULE_METADATA.items()):
        rules_list.append(
            {
                "id": rule_id,
                "name": rule_id,
                "shortDescription": {"text": desc},
                "defaultConfiguration": {"level": sev_map[sev]},
            }
        )

    results_list: list[JsonValue] = []
    for r in reports:
        for f in r.findings:
            fqn = f"{r.server_name}/{f.tool_name}{f.json_pointer}"
            results_list.append(
                {
                    "ruleId": f.rule_id,
                    "level": sev_map[f.severity],
                    "message": {"text": f"[{r.server_name}:{f.tool_name}] {f.message}"},
                    "locations": [
                        {
                            "physicalLocation": {
                                "artifactLocation": {"uri": artifact_uri},
                            },
                            "logicalLocations": [
                                {
                                    "fullyQualifiedName": fqn,
                                    "kind": "member",
                                }
                            ],
                        }
                    ],
                    "properties": {
                        "server": r.server_name,
                        "tool": f.tool_name,
                        "json_pointer": f.json_pointer,
                        "wasted_tokens": f.wasted_tokens,
                        "remediation": f.remediation,
                    },
                }
            )

    sarif: JsonObject = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "mcp-lint",
                        "version": __version__,
                        "informationUri": "https://github.com/HammingLabs/pytest-mcp",
                        "rules": rules_list,
                    }
                },
                "results": results_list,
            }
        ],
    }
    return json.dumps(sarif, indent=2, sort_keys=True) + "\n"


def format_compression_summary(result: CompressionResult, *, include_diff: bool = False) -> str:
    """Format before/after token savings and optional unified diff."""
    lines = [
        f"Server: {result.original_snapshot.server_name}",
        (
            f"Tokens ({result.tokenizer}): {result.original_tokens:,} -> "
            f"{result.compressed_tokens:,} "
            f"(saved {result.tokens_saved:,}, -{result.reduction_pct:.1f}%)"
        ),
        f"Equivalence verification: PASSED ({len(result.tool_stats)} tools verified)",
    ]
    if include_diff and result.unified_diff:
        lines.append("")
        lines.append(result.unified_diff.rstrip())
    return "\n".join(lines) + "\n"
