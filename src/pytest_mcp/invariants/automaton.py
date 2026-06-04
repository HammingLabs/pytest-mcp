"""Deterministic Finite Automaton (SafetyDFA) verifier for MCP trajectories."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from pytest_mcp.invariants.trace import ExecutionTrace, TrajectoryEvent

TransitionCondition = Callable[[TrajectoryEvent], bool]


@dataclass(frozen=True, slots=True)
class DfaTransition:
    """Single deterministic guarded transition `source --[condition]--> target`."""

    source: str
    target: str
    condition: TransitionCondition
    label: str = ""


@dataclass(frozen=True, slots=True)
class DfaRunResult:
    """Outcome of running a SafetyDFA over an ExecutionTrace."""

    name: str
    accepted: bool
    final_state: str
    failing_step: int | None
    state_history: tuple[str, ...]
    witness: str


class SafetyDFA:
    """Deterministic finite automaton verifying protocol & workflow safety invariants."""

    def __init__(
        self,
        *,
        name: str,
        initial_state: str,
        accepting_states: set[str] | frozenset[str],
        transitions: Sequence[DfaTransition],
        error_states: set[str] | frozenset[str] = frozenset(),
    ) -> None:
        self.name = name
        self.initial_state = initial_state
        self.accepting_states = frozenset(accepting_states)
        self.error_states = frozenset(error_states)
        self._transitions = tuple(transitions)

    def evaluate(self, trace: ExecutionTrace) -> DfaRunResult:
        """Execute DFA over `trace`, recording state history and earliest rejecting step."""
        state = self.initial_state
        history: list[str] = [state]
        earliest_err_step: int | None = None

        for ev in trace.events:
            next_state = state
            for tr in self._transitions:
                if tr.source == state and tr.condition(ev):
                    next_state = tr.target
                    break
            state = next_state
            history.append(state)
            if state in self.error_states and earliest_err_step is None:
                earliest_err_step = ev.step

        accepted = state in self.accepting_states and state not in self.error_states
        if accepted:
            return DfaRunResult(
                name=self.name,
                accepted=True,
                final_state=state,
                failing_step=None,
                state_history=tuple(history),
                witness="",
            )

        fail_step = earliest_err_step if earliest_err_step is not None else max(0, len(trace) - 1)
        if len(trace) > 0 and fail_step < len(trace):
            ev_label = trace[fail_step].label
            witness = (
                f"SafetyDFA '{self.name}' rejected at step {fail_step} "
                f"(call={ev_label!r}, state={state!r}, path={' -> '.join(history)})"
            )
        else:
            witness = f"SafetyDFA '{self.name}' ended in non-accepting state {state!r}"

        return DfaRunResult(
            name=self.name,
            accepted=False,
            final_state=state,
            failing_step=fail_step if len(trace) > 0 else 0,
            state_history=tuple(history),
            witness=witness,
        )
