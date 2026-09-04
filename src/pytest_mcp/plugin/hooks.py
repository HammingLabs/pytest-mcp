"""Pytest plugin hooks and auto-discovered fixtures registered via pytest11.

Submodule imports are deferred inside fixtures so pytest startup stays fast and
coverage measurement captures all pytest_mcp modules cleanly.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pytest_mcp.invariants.trace import ExecutionTrace
    from pytest_mcp.plugin.fixtures import (
        McpChaosController,
        McpInvariantController,
        McpVcrController,
    )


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


def pytest_configure(config: pytest.Config) -> None:
    """Register pytest-mcp markers so --strict-markers passes cleanly."""
    config.addinivalue_line(
        "markers",
        "mcp_cassette(name, record_mode=None): bind a specific .mcp-cassette.json file to a test.",
    )
    config.addinivalue_line(
        "markers",
        "mcp_chaos(seed=0): configure deterministic chaos injection for a test.",
    )
    config.addinivalue_line(
        "markers",
        "mcp_invariants(*invariants): enforce formal LTL_f / DFA invariants on teardown.",
    )


@pytest.fixture
def mcp_trace() -> ExecutionTrace:
    """Per-test ExecutionTrace collecting every MCP call routed through pytest-mcp."""
    from pytest_mcp.invariants.trace import ExecutionTrace

    return ExecutionTrace()


@pytest.fixture
def mcp_chaos(request: pytest.FixtureRequest) -> McpChaosController:
    """Per-test deterministic chaos fault-injection controller."""
    from pytest_mcp.plugin.fixtures import McpChaosController

    cli_seed = int(request.config.getoption("--mcp-chaos-seed") or 0)
    marker = request.node.get_closest_marker("mcp_chaos")
    seed = int(marker.kwargs.get("seed", cli_seed)) if marker is not None else cli_seed
    return McpChaosController(seed=seed)


@pytest.fixture
def mcp_invariants(
    request: pytest.FixtureRequest,
    mcp_trace: ExecutionTrace,
) -> Iterator[McpInvariantController]:
    """Per-test invariant controller with automatic teardown verification."""
    from pytest_mcp.plugin.fixtures import McpInvariantController

    controller = McpInvariantController(mcp_trace)
    marker = request.node.get_closest_marker("mcp_invariants")
    if marker is not None and marker.args:
        controller.require(*marker.args)
    yield controller
    controller.verify_if_pending()


@pytest.fixture
def mcp_vcr(
    request: pytest.FixtureRequest,
    mcp_chaos: McpChaosController,
    mcp_trace: ExecutionTrace,
) -> McpVcrController:
    """Per-test VCR controller composing cassette replay, chaos faults, and trace capture."""
    from pytest_mcp.plugin.fixtures import (
        McpVcrController,
        parse_record_mode,
        sanitize_cassette_stem,
    )

    raw_dir = request.config.getoption("--mcp-cassette-dir")
    if isinstance(raw_dir, str) and raw_dir:
        cassette_dir = Path(raw_dir)
    else:
        cassette_dir = Path(request.path).parent / "cassettes"

    cli_mode = parse_record_mode(request.config.getoption("--mcp-record"))
    strict_schemas = bool(request.config.getoption("--mcp-strict-schemas"))

    marker = request.node.get_closest_marker("mcp_cassette")
    default_stem = sanitize_cassette_stem(request.node.name)
    record_mode = cli_mode
    if marker is not None:
        if marker.args and isinstance(marker.args[0], str):
            default_stem = sanitize_cassette_stem(marker.args[0])
        if "record_mode" in marker.kwargs and marker.kwargs["record_mode"] is not None:
            record_mode = parse_record_mode(marker.kwargs["record_mode"])

    return McpVcrController(
        cassette_dir=cassette_dir,
        default_stem=default_stem,
        record_mode=record_mode,
        chaos=mcp_chaos,
        trace=mcp_trace,
        strict_schemas=strict_schemas,
    )
