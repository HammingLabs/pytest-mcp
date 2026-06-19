"""All 8 built-in composable MCP trajectory safety invariants."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from pytest_mcp.errors import InvariantViolationError
from pytest_mcp.invariants.automaton import SafetyDFA
from pytest_mcp.invariants.ltl import (
    Always,
    Atom,
    Implies,
    LtlFormula,
    Not,
    Once,
    Previously,
    evaluate_ltlf,
)
from pytest_mcp.invariants.trace import ExecutionTrace, TrajectoryEvent


@dataclass(frozen=True, slots=True)
class InvariantCheckResult:
    """Unified check result returned by any LTL_f, SafetyDFA, or built-in invariant."""

    name: str
    passed: bool
    failing_step: int | None = None
    witness: str = ""


@runtime_checkable
class TrajectoryInvariant(Protocol):
    """Protocol implemented by every built-in and custom invariant."""

    @property
    def name(self) -> str: ...

    def check(self, trace: ExecutionTrace) -> InvariantCheckResult: ...


@dataclass(frozen=True, slots=True)
class LtlInvariant:
    """Wrap any LTL_f formula as a named TrajectoryInvariant."""

    name: str
    formula: LtlFormula

    def check(self, trace: ExecutionTrace) -> InvariantCheckResult:
        res = evaluate_ltlf(self.formula, trace)
        return InvariantCheckResult(
            name=self.name,
            passed=res.satisfied,
            failing_step=res.failing_step,
            witness=res.witness,
        )


@dataclass(frozen=True, slots=True)
class DfaInvariant:
    """Wrap a SafetyDFA as a TrajectoryInvariant."""

    dfa: SafetyDFA

    @property
    def name(self) -> str:
        return self.dfa.name

    def check(self, trace: ExecutionTrace) -> InvariantCheckResult:
        res = self.dfa.evaluate(trace)
        return InvariantCheckResult(
            name=self.dfa.name,
            passed=res.accepted,
            failing_step=res.failing_step,
            witness=res.witness,
        )


def call_atom(tool_name: str, *, require_success: bool = False) -> Atom:
    """Helper atomic proposition matching calls to `tool_name`."""
    label = f"ok({tool_name})" if require_success else f"call({tool_name})"

    def _pred(ev: TrajectoryEvent) -> bool:
        if ev.tool_name != tool_name:
            return False
        return (not ev.is_error) if require_success else True

    return Atom(name=label, predicate=_pred)


def must_precede(
    prereq_tool: str,
    target_tool: str,
    *,
    require_prereq_success: bool = True,
) -> LtlInvariant:
    """1. Every call to `target_tool` must be strictly preceded by `prereq_tool`.

    LTL_f: G( call(target_tool) -> Y( O( prereq_tool ) ) )
    """
    prereq = call_atom(prereq_tool, require_success=require_prereq_success)
    target = call_atom(target_tool, require_success=False)
    formula = Always(Implies(target, Previously(Once(prereq))))
    return LtlInvariant(name=f"must_precede({prereq_tool} -> {target_tool})", formula=formula)


def forbid_tool(tool_name: str) -> LtlInvariant:
    """2. `tool_name` must never be invoked in the trajectory: G(!call(tool_name))."""
    formula = Always(Not(call_atom(tool_name)))
    return LtlInvariant(name=f"forbid_tool({tool_name})", formula=formula)


@dataclass(frozen=True, slots=True)
class _MaxCallsInvariant:
    tool_name: str
    limit: int

    @property
    def name(self) -> str:
        return f"max_calls({self.tool_name} <= {self.limit})"

    def check(self, trace: ExecutionTrace) -> InvariantCheckResult:
        seen = 0
        for ev in trace.events:
            if ev.tool_name == self.tool_name:
                seen += 1
                if seen > self.limit:
                    return InvariantCheckResult(
                        name=self.name,
                        passed=False,
                        failing_step=ev.step,
                        witness=(
                            f"Tool '{self.tool_name}' invoked {seen} times "
                            f"(limit: {self.limit}) at step {ev.step}"
                        ),
                    )
        return InvariantCheckResult(name=self.name, passed=True)


def max_calls(tool_name: str, limit: int) -> TrajectoryInvariant:
    """3. Tool `tool_name` is called at most `limit` times."""
    return _MaxCallsInvariant(tool_name=tool_name, limit=limit)


@dataclass(frozen=True, slots=True)
class _MaxConsecutiveErrorsInvariant:
    limit: int

    @property
    def name(self) -> str:
        return f"max_consecutive_errors(<= {self.limit})"

    def check(self, trace: ExecutionTrace) -> InvariantCheckResult:
        streak = 0
        for ev in trace.events:
            if ev.is_error:
                streak += 1
                if streak > self.limit:
                    return InvariantCheckResult(
                        name=self.name,
                        passed=False,
                        failing_step=ev.step,
                        witness=(
                            f"Observed {streak} consecutive MCP errors "
                            f"(limit: {self.limit}) at step {ev.step} (call={ev.label!r})"
                        ),
                    )
            else:
                streak = 0
        return InvariantCheckResult(name=self.name, passed=True)


def max_consecutive_errors(limit: int) -> TrajectoryInvariant:
    """4. Never exceed `limit` consecutive errored calls."""
    return _MaxConsecutiveErrorsInvariant(limit=limit)


@dataclass(frozen=True, slots=True)
class _BoundedRetriesInvariant:
    tool_name: str
    max_retries: int

    @property
    def name(self) -> str:
        return f"bounded_retries({self.tool_name} <= {self.max_retries})"

    def check(self, trace: ExecutionTrace) -> InvariantCheckResult:
        consecutive_failures = 0
        for ev in trace.events:
            if ev.tool_name != self.tool_name:
                continue
            if ev.is_error:
                consecutive_failures += 1
                if consecutive_failures > self.max_retries:
                    return InvariantCheckResult(
                        name=self.name,
                        passed=False,
                        failing_step=ev.step,
                        witness=(
                            f"Tool '{self.tool_name}' retried and failed {consecutive_failures} "
                            f"consecutive times (max_retries: {self.max_retries}) "
                            f"at step {ev.step}"
                        ),
                    )
            else:
                consecutive_failures = 0
        return InvariantCheckResult(name=self.name, passed=True)


def bounded_retries(tool_name: str, max_retries: int) -> TrajectoryInvariant:
    """5. Consecutive failed retry attempts for `tool_name` stay <= `max_retries`."""
    return _BoundedRetriesInvariant(tool_name=tool_name, max_retries=max_retries)


@dataclass(frozen=True, slots=True)
class _MaxTotalCallsInvariant:
    limit: int

    @property
    def name(self) -> str:
        return f"max_total_calls(<= {self.limit})"

    def check(self, trace: ExecutionTrace) -> InvariantCheckResult:
        tool_calls = 0
        for ev in trace.events:
            if ev.method == "tools/call":
                tool_calls += 1
                if tool_calls > self.limit:
                    return InvariantCheckResult(
                        name=self.name,
                        passed=False,
                        failing_step=ev.step,
                        witness=(
                            f"Total tools/call count reached {tool_calls} "
                            f"(limit: {self.limit}) at step {ev.step} (call={ev.label!r})"
                        ),
                    )
        return InvariantCheckResult(name=self.name, passed=True)


def max_total_calls(limit: int) -> TrajectoryInvariant:
    """6. Total `tools/call` invocations across the entire trajectory stay <= `limit`."""
    return _MaxTotalCallsInvariant(limit=limit)


@dataclass(frozen=True, slots=True)
class _MaxResponseBytesInvariant:
    limit_bytes: int

    @property
    def name(self) -> str:
        return f"max_response_bytes(<= {self.limit_bytes})"

    def check(self, trace: ExecutionTrace) -> InvariantCheckResult:
        for ev in trace.events:
            if ev.response_bytes > self.limit_bytes:
                return InvariantCheckResult(
                    name=self.name,
                    passed=False,
                    failing_step=ev.step,
                    witness=(
                        f"Response at step {ev.step} (call={ev.label!r}) was "
                        f"{ev.response_bytes:,} bytes (limit: {self.limit_bytes:,})"
                    ),
                )
        return InvariantCheckResult(name=self.name, passed=True)


def max_response_bytes(limit_bytes: int) -> TrajectoryInvariant:
    """7. Every MCP response payload stays <= `limit_bytes`."""
    return _MaxResponseBytesInvariant(limit_bytes=limit_bytes)


@dataclass(frozen=True, slots=True)
class _NoInfinitePaginationInvariant:
    tool_name: str
    cursor_arg: str = "cursor"
    max_repeats: int = 1

    @property
    def name(self) -> str:
        return f"no_infinite_pagination({self.tool_name})"

    def check(self, trace: ExecutionTrace) -> InvariantCheckResult:
        seen_cursors: Counter[str] = Counter()
        for ev in trace.events:
            if ev.tool_name != self.tool_name:
                continue
            cursor_val = ev.arguments.get(self.cursor_arg)
            if cursor_val is None:
                continue
            key = json.dumps(cursor_val, sort_keys=True)
            seen_cursors[key] += 1
            if seen_cursors[key] > self.max_repeats:
                return InvariantCheckResult(
                    name=self.name,
                    passed=False,
                    failing_step=ev.step,
                    witness=(
                        f"Pagination trap on '{self.tool_name}': cursor {key} repeated "
                        f"{seen_cursors[key]} times at step {ev.step}"
                    ),
                )
        return InvariantCheckResult(name=self.name, passed=True)


def no_infinite_pagination(
    tool_name: str, *, cursor_arg: str = "cursor", max_repeats: int = 1
) -> TrajectoryInvariant:
    """8. Reject trajectories that re-request the same pagination cursor repeatedly."""
    return _NoInfinitePaginationInvariant(
        tool_name=tool_name, cursor_arg=cursor_arg, max_repeats=max_repeats
    )


def verify_invariants(
    trace: ExecutionTrace,
    invariants: Sequence[TrajectoryInvariant],
) -> list[InvariantCheckResult]:
    """Verify all invariants against `trace`; raise InvariantViolationError on first failure."""
    results: list[InvariantCheckResult] = []
    for inv in invariants:
        res = inv.check(trace)
        results.append(res)
        if not res.passed:
            raise InvariantViolationError(
                res.witness or f"Invariant '{res.name}' violated",
                invariant_name=res.name,
                failing_step=res.failing_step,
                witness=res.witness,
                trace=trace,
            )
    return results
