"""Typed pytest fixture controllers composing VCR, Chaos, Tracing, and Invariants."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from pytest_mcp.chaos.faults import ChaosEvent, ChaosFault, ChaosSchedule, ChaosTransport, FaultRule
from pytest_mcp.chaos.rules import Always, FaultTrigger
from pytest_mcp.errors import InvariantViolationError
from pytest_mcp.invariants.builtins import (
    InvariantCheckResult,
    TrajectoryInvariant,
    verify_invariants,
)
from pytest_mcp.invariants.trace import ExecutionTrace, TracingTransport
from pytest_mcp.plugin.diff import format_trajectory_table
from pytest_mcp.protocol.mcp_types import McpTransport
from pytest_mcp.protocol.stdio_transport import StdioTransport
from pytest_mcp.vcr.cassette import TransportKind
from pytest_mcp.vcr.matcher import MatcherConfig
from pytest_mcp.vcr.proxy import LoopbackHttpVcrProxy
from pytest_mcp.vcr.redactor import CassetteRedactor
from pytest_mcp.vcr.replay import RecordMode, VcrTransport

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def sanitize_cassette_stem(node_name: str) -> str:
    """Convert a pytest node name into a clean, cross-platform cassette filename stem."""
    cleaned = _SAFE_NAME_RE.sub("_", node_name).strip("._")
    return cleaned or "mcp_test"


class McpChaosController:
    """Controller exposed by the `mcp_chaos` pytest fixture."""

    def __init__(self, *, seed: int = 0) -> None:
        self._seed = seed
        self._schedule = ChaosSchedule()

    @property
    def seed(self) -> int:
        return self._seed

    @property
    def schedule(self) -> ChaosSchedule:
        return self._schedule

    @property
    def events(self) -> tuple[ChaosEvent, ...]:
        return self._schedule.events

    def add_rule(self, rule: FaultRule) -> McpChaosController:
        self._schedule.add(rule)
        return self

    def inject(
        self,
        fault: ChaosFault,
        *,
        trigger: FaultTrigger | None = None,
        tool: str | None = None,
        method: str | None = None,
    ) -> McpChaosController:
        """Register a deterministic chaos fault rule on the active schedule."""
        rule = FaultRule(
            fault=fault,
            trigger=trigger if trigger is not None else Always(),
            tool=tool,
            method=method,
        )
        self._schedule.add(rule)
        return self

    def reset(self) -> None:
        self._schedule.reset()


class McpInvariantController:
    """Controller exposed by the `mcp_invariants` pytest fixture."""

    def __init__(self, trace: ExecutionTrace) -> None:
        self._trace = trace
        self._invariants: list[TrajectoryInvariant] = []
        self._verified = False

    @property
    def invariants(self) -> tuple[TrajectoryInvariant, ...]:
        return tuple(self._invariants)

    def require(self, *invariants: TrajectoryInvariant) -> McpInvariantController:
        """Register one or more trajectory invariants to enforce on the test's ExecutionTrace."""
        self._invariants.extend(invariants)
        self._verified = False
        return self

    def verify(self, trace: ExecutionTrace | None = None) -> list[InvariantCheckResult]:
        """Verify all registered invariants immediately, attaching an ASCII witness table."""
        target = trace if trace is not None else self._trace
        self._verified = True
        try:
            return verify_invariants(target, self._invariants)
        except InvariantViolationError as exc:
            table = format_trajectory_table(
                target,
                highlight_step=exc.failing_step,
                invariant_name=exc.invariant_name,
                witness=exc.witness,
            )
            raise InvariantViolationError(
                f"{exc}\n\n{table}",
                invariant_name=exc.invariant_name,
                failing_step=exc.failing_step,
                witness=exc.witness,
                trace=target,
                formatted_diff=table,
            ) from None

    def verify_if_pending(self) -> None:
        """Run automatic teardown verification if invariants were registered and not yet checked."""
        if self._invariants and not self._verified:
            self.verify()


class McpVcrController:
    """Controller exposed by the `mcp_vcr` pytest fixture.

    Composes `VcrTransport` -> `ChaosTransport` -> `TracingTransport` so a single wrapped
    transport automatically records/replays, injects chaos faults, and populates `mcp_trace`.
    """

    def __init__(
        self,
        *,
        cassette_dir: Path,
        default_stem: str,
        record_mode: RecordMode,
        chaos: McpChaosController,
        trace: ExecutionTrace,
        strict_schemas: bool = False,
    ) -> None:
        self._cassette_dir = cassette_dir
        self._default_stem = default_stem
        self._record_mode: RecordMode = record_mode
        self._chaos = chaos
        self._trace = trace
        self._strict_schemas = strict_schemas

    @property
    def record_mode(self) -> RecordMode:
        return self._record_mode

    @property
    def strict_schemas(self) -> bool:
        return self._strict_schemas

    def cassette_path(self, name: str | None = None) -> Path:
        stem = sanitize_cassette_stem(name) if name is not None else self._default_stem
        filename = stem if stem.endswith(".mcp-cassette.json") else f"{stem}.mcp-cassette.json"
        return self._cassette_dir / filename

    def wrap(
        self,
        upstream: McpTransport | None = None,
        *,
        cassette_name: str | None = None,
        record_mode: RecordMode | None = None,
        server_name: str = "mcp-server",
        transport_kind: TransportKind = "stdio",
        matcher_config: MatcherConfig | None = None,
        redactor: CassetteRedactor | None = None,
    ) -> TracingTransport:
        """Build a composed VCR + Chaos + Tracing transport backed by a cassette file."""
        mode = record_mode if record_mode is not None else self._record_mode
        vcr = VcrTransport(
            self.cassette_path(cassette_name),
            upstream=upstream,
            record_mode=mode,
            server_name=server_name,
            transport_kind=transport_kind,
            matcher_config=matcher_config,
            redactor=redactor,
        )
        chaos_layer = ChaosTransport(vcr, self._chaos.schedule)
        return TracingTransport(chaos_layer, self._trace)

    def stdio(
        self,
        command: Sequence[str],
        *,
        cwd: Path | str | None = None,
        cassette_name: str | None = None,
        record_mode: RecordMode | None = None,
        server_name: str = "stdio-mcp",
    ) -> TracingTransport:
        """Wrap a stdio MCP server command in VCR + Chaos + Tracing."""
        upstream = StdioTransport(command, cwd=cwd)
        return self.wrap(
            upstream,
            cassette_name=cassette_name,
            record_mode=record_mode,
            server_name=server_name,
            transport_kind="stdio",
        )

    def http_proxy(
        self,
        upstream_url: str | None = None,
        *,
        cassette_name: str | None = None,
        record_mode: RecordMode | None = None,
        server_name: str = "http-mcp",
    ) -> LoopbackHttpVcrProxy:
        """Create a loopback 127.0.0.1 HTTP VCR proxy bound to the test's cassette path."""
        mode = record_mode if record_mode is not None else self._record_mode
        return LoopbackHttpVcrProxy(
            self.cassette_path(cassette_name),
            upstream_url=upstream_url,
            record_mode=mode,
            server_name=server_name,
        )


def parse_record_mode(raw: object) -> RecordMode:
    if raw == "once":
        return "once"
    if raw == "new_episodes":
        return "new_episodes"
    if raw == "all":
        return "all"
    return "none"
