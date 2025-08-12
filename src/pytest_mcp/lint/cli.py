"""CLI entry point for mcp-lint (expanded in M1)."""

from __future__ import annotations

import click


@click.group()
def main() -> None:
    """Lint and compress MCP server tool schemas."""


if __name__ == "__main__":
    main()
