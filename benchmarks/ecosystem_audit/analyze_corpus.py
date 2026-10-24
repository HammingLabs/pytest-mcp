"""Analyze captured public MCP server snapshots with mcp-lint and lossless schema compression."""

from __future__ import annotations

import csv
import json
import statistics
from collections import Counter
from pathlib import Path

from pytest_mcp.lint.compressor import compress_snapshot
from pytest_mcp.lint.rules import LintConfig, lint_snapshot
from pytest_mcp.protocol.http_transport import load_snapshot_file

AUDIT_DIR = Path(__file__).resolve().parent
SNAPSHOTS_DIR = AUDIT_DIR / "snapshots"


def analyze_all() -> dict[str, object]:
    rows: list[dict[str, object]] = []
    rule_counts: Counter[str] = Counter()
    rule_servers: dict[str, set[str]] = {}

    cfg = LintConfig(tokenizer="o200k_base", provider="openai")

    for snap_path in sorted(SNAPSHOTS_DIR.glob("*.json")):
        raw = json.loads(snap_path.read_text(encoding="utf-8"))
        package = str(raw.get("package", snap_path.stem))
        category = str(raw.get("category", "uncategorized"))
        snap = load_snapshot_file(snap_path)[0]

        report = lint_snapshot(snap, config=cfg)
        comp = compress_snapshot(snap, tokenizer="o200k_base", provider="openai")

        for f in report.findings:
            rule_counts[f.rule_id] += 1
            rule_servers.setdefault(f.rule_id, set()).add(snap_path.stem)

        tr = report.token_report
        rows.append(
            {
                "id": snap_path.stem,
                "package": package,
                "server_name": snap.server_name,
                "category": category,
                "tools": tr.tool_count,
                "o200k_tokens": tr.total_tokens,
                "cl100k_tokens": tr.cross_tokenizer_totals["cl100k_base"],
                "claude_est_tokens": tr.cross_tokenizer_totals["claude_est"],
                "desc_tokens": tr.description_tokens,
                "schema_tokens": tr.schema_tokens,
                "ten_turn_tax": tr.multi_turn_tax[10],
                "compressed_tokens": comp.compressed_tokens,
                "tokens_saved": comp.tokens_saved,
                "reduction_pct": round(comp.reduction_pct, 2),
                "errors": report.error_count,
                "warnings": report.warning_count,
                "infos": report.info_count,
                "ambiguous_pairs": len(report.ambiguous_pairs),
                "top_rules": ",".join(sorted({f.rule_id for f in report.findings})),
            }
        )

    rows.sort(key=lambda r: int(str(r["o200k_tokens"])), reverse=True)

    token_vals = [int(str(r["o200k_tokens"])) for r in rows]
    tool_vals = [int(str(r["tools"])) for r in rows]
    total_before = sum(token_vals)
    total_after = sum(int(str(r["compressed_tokens"])) for r in rows)

    summary = {
        "servers_analyzed": len(rows),
        "total_tools": sum(tool_vals),
        "total_o200k_tokens": total_before,
        "total_compressed_tokens": total_after,
        "total_tokens_saved": total_before - total_after,
        "overall_reduction_pct": round(
            ((total_before - total_after) / total_before * 100.0) if total_before else 0.0, 2
        ),
        "median_tokens": int(statistics.median(token_vals)) if token_vals else 0,
        "mean_tokens": round(statistics.mean(token_vals), 1) if token_vals else 0.0,
        "max_tokens": max(token_vals) if token_vals else 0,
        "servers_over_8k_tokens": sum(1 for t in token_vals if t > 8000),
        "servers_with_ambiguous_pairs": sum(1 for r in rows if int(str(r["ambiguous_pairs"])) > 0),
        "rule_finding_counts": dict(sorted(rule_counts.items())),
        "rule_affected_server_counts": {k: len(v) for k, v in sorted(rule_servers.items())},
        "servers": rows,
    }

    (AUDIT_DIR / "audit_results.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    if rows:
        fieldnames = list(rows[0].keys())
        with (AUDIT_DIR / "audit_results.csv").open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)

    return summary


if __name__ == "__main__":
    result = analyze_all()
    print(
        f"Analyzed {result['servers_analyzed']} live MCP servers "
        f"({result['total_tools']} total tools, {result['total_o200k_tokens']:,} o200k tokens -> "
        f"{result['total_compressed_tokens']:,} compressed, "
        f"-{result['overall_reduction_pct']:.2f}% lossless)."
    )
