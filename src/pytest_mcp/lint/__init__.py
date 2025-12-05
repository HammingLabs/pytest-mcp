"""Static schema linter, ambiguity detector, and lossless JSON Schema compressor."""

from __future__ import annotations

from pytest_mcp.lint.ambiguity import AmbiguousToolPair, find_ambiguous_tool_pairs, jaro_winkler
from pytest_mcp.lint.compressor import (
    CompressionResult,
    ToolCompressionStats,
    compress_snapshot,
    compress_tool_schema,
    verify_schema_equivalence,
)
from pytest_mcp.lint.reporters import (
    format_compression_summary,
    format_json_report,
    format_markdown_report,
    format_sarif_report,
    format_table_report,
)
from pytest_mcp.lint.rules import LintConfig, LintFinding, LintReport, lint_snapshot
from pytest_mcp.lint.tokenizers import (
    ServerTokenReport,
    ToolTokenBreakdown,
    count_tokens,
    measure_server_tokens,
    measure_tool_tokens,
)

__all__ = [
    "AmbiguousToolPair",
    "CompressionResult",
    "LintConfig",
    "LintFinding",
    "LintReport",
    "ServerTokenReport",
    "ToolCompressionStats",
    "ToolTokenBreakdown",
    "compress_snapshot",
    "compress_tool_schema",
    "count_tokens",
    "find_ambiguous_tool_pairs",
    "format_compression_summary",
    "format_json_report",
    "format_markdown_report",
    "format_sarif_report",
    "format_table_report",
    "jaro_winkler",
    "lint_snapshot",
    "measure_server_tokens",
    "measure_tool_tokens",
    "verify_schema_equivalence",
]
