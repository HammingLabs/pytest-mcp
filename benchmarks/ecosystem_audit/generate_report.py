"""Generate reproducible RESULTS.md from audit_results.json and chaos_eval.json."""

from __future__ import annotations

import json
from pathlib import Path

AUDIT_DIR = Path(__file__).resolve().parent


def generate_markdown() -> str:
    audit = json.loads((AUDIT_DIR / "audit_results.json").read_text(encoding="utf-8"))
    chaos = json.loads((AUDIT_DIR / "chaos_eval.json").read_text(encoding="utf-8"))

    lines: list[str] = [
        "# Public MCP Server Ecosystem Audit Results",
        "",
        "All measurements below are generated deterministically from live JSON-RPC 2.0 "
        "`initialize` + `tools/list` handshakes captured via `pytest-mcp` (`StdioTransport`) "
        "and committed in `snapshots/`.",
        "",
        "## Corpus Summary",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Live-captured public MCP servers | {audit['servers_analyzed']} |",
        f"| Total tool definitions audited | {audit['total_tools']} |",
        f"| Combined `o200k_base` tokens (all servers) | {audit['total_o200k_tokens']:,} |",
        f"| Median tokens per server | {audit['median_tokens']:,} |",
        f"| Largest single server manifest | {audit['max_tokens']:,} |",
        f"| Servers exceeding 8,000-token budget (`MCP001`) | {audit['servers_over_8k_tokens']} |",
        (
            f"| Servers with ambiguous tool pairs (`MCP014`) | "
            f"{audit['servers_with_ambiguous_pairs']} |"
        ),
        (
            f"| Lossless AST compression savings (verified) | "
            f"-{audit['total_tokens_saved']:,} tokens (-{audit['overall_reduction_pct']:.2f}%) |"
        ),
        "",
        "## Per-Server Breakdown (Sorted by `o200k_base` Tokens)",
        "",
        "| Server Package | Tools | o200k | 10-Turn Tax | Compressed | Saved | Ambiguous |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]

    for row in audit["servers"]:
        lines.append(
            f"| `{row['package']}` | {row['tools']} | {row['o200k_tokens']:,} | "
            f"{row['ten_turn_tax']:,} | {row['compressed_tokens']:,} | "
            f"-{row['reduction_pct']:.1f}% | {row['ambiguous_pairs']} |"
        )

    lines.extend(
        [
            "",
            "## Most Frequent Lint Rules Across Captured Servers",
            "",
            "| Rule | Findings | Servers Affected |",
            "|---|---:|---:|",
        ]
    )
    for rule_id, count in audit["rule_finding_counts"].items():
        srv_cnt = audit["rule_affected_server_counts"].get(rule_id, 0)
        lines.append(f"| `{rule_id}` | {count} | {srv_cnt} / {audit['servers_analyzed']} |")

    lines.extend(
        [
            "",
            "## Deterministic Chaos & Invariant Harness Evaluation",
            "",
            "| Scenario | Agent | Calls | Invariant Violated |",
            "|---|---|---:|---|",
        ]
    )
    for sc in chaos["scenarios"]:
        viol = f"`{sc['violation']}`" if sc["invariant_failed"] else "None (passed)"
        lines.append(f"| `{sc['scenario']}` | {sc['agent']} | {sc['calls']} | {viol} |")

    lines.extend(
        [
            "",
            "## Reproducing This Audit",
            "",
            "```bash",
            "uv run python benchmarks/ecosystem_audit/analyze_corpus.py",
            "uv run python benchmarks/ecosystem_audit/chaos_eval.py",
            "uv run python benchmarks/ecosystem_audit/generate_report.py",
            "```",
            "",
        ]
    )
    text = "\n".join(lines)
    (AUDIT_DIR / "RESULTS.md").write_text(text, encoding="utf-8")
    return text


if __name__ == "__main__":
    md = generate_markdown()
    print(f"Wrote RESULTS.md ({len(md.splitlines())} lines).")
