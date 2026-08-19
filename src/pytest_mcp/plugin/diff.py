"""Deterministic ASCII trajectory table and step-by-step trajectory diff formatter."""

from __future__ import annotations

import difflib
import json

from pytest_mcp.invariants.trace import ExecutionTrace, TrajectoryEvent


def _short_args(ev: TrajectoryEvent, max_len: int = 34) -> str:
    raw = json.dumps(ev.arguments, separators=(",", ":"), sort_keys=True)
    if len(raw) <= max_len:
        return raw
    return raw[: max_len - 3] + "..."


def format_trajectory_table(
    trace: ExecutionTrace,
    *,
    highlight_step: int | None = None,
    invariant_name: str | None = None,
    witness: str | None = None,
) -> str:
    """Render an ASCII trajectory timeline highlighting the exact failing step."""
    lines: list[str] = []
    if invariant_name:
        lines.append(f"Invariant violation: {invariant_name}")
    if witness:
        lines.append(f"Witness: {witness}")
    lines.append("-" * 96)
    lines.append(
        f"{'STEP':>4}  {'STATUS':<7} {'CALL':<24} {'ARGS':<34} {'BYTES':>7} {'MS':>6}  NOTE"
    )
    lines.append("-" * 96)

    if len(trace) == 0:
        lines.append("  (empty trajectory: 0 MCP calls recorded)")
    else:
        for ev in trace.events:
            if ev.fault_injected:
                status = "CHAOS"
            elif ev.is_error:
                status = "ERROR"
            else:
                status = "OK"
            note_parts: list[str] = []
            if ev.fault_injected:
                note_parts.append(ev.fault_injected)
            elif ev.error_code is not None:
                note_parts.append(f"code={ev.error_code}")
            elif ev.error_message:
                note_parts.append(ev.error_message[:24])
            if highlight_step is not None and ev.step == highlight_step:
                note_parts.append("<<< VIOLATION")
            note = " ".join(note_parts)
            marker = ">" if (highlight_step is not None and ev.step == highlight_step) else " "
            lines.append(
                f"{marker}{ev.step:>3}  {status:<7} {ev.label[:24]:<24} "
                f"{_short_args(ev):<34} {ev.response_bytes:>7} {ev.latency_ms:>6.1f}  {note}"
            )
    lines.append("-" * 96)
    return "\n".join(lines)


def format_trajectory_diff(expected: ExecutionTrace, actual: ExecutionTrace) -> str:
    """Render a unified step-by-step diff between expected and actual MCP trajectories."""

    def _to_lines(trace: ExecutionTrace) -> list[str]:
        out: list[str] = []
        for ev in trace.events:
            status = "ERR" if ev.is_error else "OK"
            out.append(
                f"step={ev.step} {status} {ev.label} "
                f"args={json.dumps(ev.arguments, separators=(',', ':'), sort_keys=True)}\n"
            )
        return out

    diff = difflib.unified_diff(
        _to_lines(expected),
        _to_lines(actual),
        fromfile="expected.trajectory",
        tofile="actual.trajectory",
    )
    return "".join(diff)
