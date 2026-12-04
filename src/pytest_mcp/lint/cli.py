"""CLI entry point for `mcp-lint audit` and `mcp-lint compress`."""

from __future__ import annotations

import asyncio
import json
import shlex
import sys
from pathlib import Path
from typing import Literal, cast

import click

from pytest_mcp._version import __version__
from pytest_mcp.errors import PytestMcpError
from pytest_mcp.lint.compressor import compress_snapshot
from pytest_mcp.lint.reporters import (
    format_compression_summary,
    format_json_report,
    format_markdown_report,
    format_sarif_report,
    format_table_report,
)
from pytest_mcp.lint.rules import LintConfig, lint_snapshot
from pytest_mcp.lint.tokenizers import ProviderName, TokenizerName
from pytest_mcp.protocol.http_transport import StreamableHttpTransport, load_snapshot_file
from pytest_mcp.protocol.mcp_types import McpServerSnapshot
from pytest_mcp.protocol.stdio_transport import StdioTransport


def _load_snapshots_from_source(
    *,
    stdio: str | None,
    url: str | None,
    snapshot: Path | None,
    timeout: float,
) -> list[McpServerSnapshot]:
    provided = sum(1 for x in (stdio, url, snapshot) if x is not None)
    if provided != 1:
        raise click.UsageError("Specify exactly one of --stdio, --url, or --snapshot.")

    if snapshot is not None:
        return load_snapshot_file(snapshot)

    async def _fetch() -> McpServerSnapshot:
        if stdio is not None:
            cmd = shlex.split(stdio)
            async with StdioTransport(cmd) as transport:
                return await transport.capture_snapshot(timeout_s=timeout)
        assert url is not None
        async with StreamableHttpTransport(url, timeout_s=timeout) as transport:
            return await transport.capture_snapshot(timeout_s=timeout)

    return [asyncio.run(_fetch())]


@click.group()
@click.version_option(version=__version__, prog_name="mcp-lint")
def main() -> None:
    """Audit MCP tool context-window bloat and losslessly compress JSON Schemas."""


@main.command("audit")
@click.option("--stdio", type=str, default=None, help="Stdio command to launch an MCP server.")
@click.option("--url", type=str, default=None, help="Streamable HTTP MCP server endpoint URL.")
@click.option(
    "--snapshot",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Offline tools/list or snapshot JSON file.",
)
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["table", "json", "markdown", "sarif"]),
    default="table",
    show_default=True,
    help="Output report format.",
)
@click.option(
    "--tokenizer",
    type=click.Choice(["o200k_base", "cl100k_base", "claude_est", "llama3_est"]),
    default="o200k_base",
    show_default=True,
    help="Primary tokenizer for token accounting.",
)
@click.option(
    "--provider",
    type=click.Choice(["openai", "anthropic", "raw"]),
    default="openai",
    show_default=True,
    help="Tool framing envelope overhead model.",
)
@click.option("--max-tokens", type=int, default=8_000, show_default=True)
@click.option("--max-tool-tokens", type=int, default=500, show_default=True)
@click.option("--max-tools", type=int, default=25, show_default=True)
@click.option(
    "--fail-on",
    type=click.Choice(["error", "warning", "info", "none"]),
    default="error",
    show_default=True,
    help="Exit non-zero when findings at or above this severity exist.",
)
@click.option(
    "--output",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Write formatted report to a file instead of stdout.",
)
@click.option("--timeout", type=float, default=15.0, show_default=True)
def audit_cmd(
    stdio: str | None,
    url: str | None,
    snapshot: Path | None,
    fmt: str,
    tokenizer: str,
    provider: str,
    max_tokens: int,
    max_tool_tokens: int,
    max_tools: int,
    fail_on: str,
    output: Path | None,
    timeout: float,
) -> None:
    """Inspect an MCP server or snapshot for context-window token bloat (MCP001-MCP015)."""
    try:
        snapshots = _load_snapshots_from_source(
            stdio=stdio, url=url, snapshot=snapshot, timeout=timeout
        )
    except PytestMcpError as exc:
        click.echo(f"error: {exc}", err=True)
        sys.exit(2)

    cfg = LintConfig(
        tokenizer=cast(TokenizerName, tokenizer),
        provider=cast(ProviderName, provider),
        max_server_tokens=max_tokens,
        max_tool_tokens=max_tool_tokens,
        max_tools=max_tools,
    )
    reports = [lint_snapshot(snap, config=cfg) for snap in snapshots]

    if fmt == "json":
        rendered = format_json_report(reports)
    elif fmt == "markdown":
        rendered = format_markdown_report(reports)
    elif fmt == "sarif":
        uri = str(snapshot) if snapshot is not None else "mcp-manifest.json"
        rendered = format_sarif_report(reports, artifact_uri=uri)
    else:
        rendered = format_table_report(reports)

    if output is not None:
        output.write_text(rendered, encoding="utf-8")
    else:
        click.echo(rendered, nl=False)

    fail_level = cast(Literal["error", "warning", "info", "none"], fail_on)
    if any(r.has_failures(fail_level) for r in reports):
        sys.exit(1)


@main.command("compress")
@click.option("--stdio", type=str, default=None, help="Stdio command to launch an MCP server.")
@click.option("--url", type=str, default=None, help="Streamable HTTP MCP server endpoint URL.")
@click.option(
    "--snapshot",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Offline snapshot JSON file to compress.",
)
@click.option(
    "--tokenizer",
    type=click.Choice(["o200k_base", "cl100k_base", "claude_est", "llama3_est"]),
    default="o200k_base",
    show_default=True,
)
@click.option("--diff", "show_diff", is_flag=True, default=False, help="Print unified JSON diff.")
@click.option(
    "--output",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Write compressed snapshot JSON to this file.",
)
@click.option("--timeout", type=float, default=15.0, show_default=True)
def compress_cmd(
    stdio: str | None,
    url: str | None,
    snapshot: Path | None,
    tokenizer: str,
    show_diff: bool,
    output: Path | None,
    timeout: float,
) -> None:
    """Losslessly compress MCP tool inputSchemas and verify JSON Schema equivalence."""
    try:
        snapshots = _load_snapshots_from_source(
            stdio=stdio, url=url, snapshot=snapshot, timeout=timeout
        )
        results = [
            compress_snapshot(snap, tokenizer=cast(TokenizerName, tokenizer)) for snap in snapshots
        ]
    except PytestMcpError as exc:
        click.echo(f"error: {exc}", err=True)
        sys.exit(2)

    for res in results:
        click.echo(format_compression_summary(res, include_diff=show_diff), nl=False)

    if output is not None:
        if len(results) == 1:
            payload = results[0].compressed_snapshot.to_dict()
        else:
            payload = {"servers": [r.compressed_snapshot.to_dict() for r in results]}
        output.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
