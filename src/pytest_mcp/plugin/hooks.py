"""Pytest hook entry points for pytest-mcp (expanded in M4)."""

from __future__ import annotations

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register pytest-mcp CLI options."""
    group = parser.getgroup("mcp", "pytest-mcp deterministic MCP testing")
    group.addoption(
        "--mcp-record",
        action="store",
        default="none",
        choices=("none", "once", "new_episodes", "all"),
        help="VCR cassette recording mode (default: none).",
    )
    group.addoption(
        "--mcp-cassette-dir",
        action="store",
        default=None,
        help="Override directory for .mcp-cassette.json files.",
    )
    group.addoption(
        "--mcp-chaos-seed",
        action="store",
        type=int,
        default=0,
        help="Deterministic PRNG seed for probabilistic chaos fault rules (default: 0).",
    )
    group.addoption(
        "--mcp-strict-schemas",
        action="store_true",
        default=False,
        help="Fail tests when tool schemas drift from recorded cassettes.",
    )
