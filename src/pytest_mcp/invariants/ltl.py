"""Exact O(|phi| * n) finite-trace Linear Temporal Logic (LTL_f) evaluator."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from pytest_mcp.invariants.trace import ExecutionTrace, TrajectoryEvent

EventPredicate = Callable[[TrajectoryEvent], bool]


class LtlFormula:
    """Base AST node for bounded finite-trace LTL_f with past-time operators."""

    def __invert__(self) -> Not:
        return Not(self)

    def __and__(self, other: LtlFormula) -> And:
        return And(self, other)

    def __or__(self, other: LtlFormula) -> Or:
        return Or(self, other)

    def implies(self, other: LtlFormula) -> Implies:
        return Implies(self, other)


@dataclass(frozen=True, slots=True)
class Atom(LtlFormula):
    """Atomic state proposition evaluated on each TrajectoryEvent."""

    name: str
    predicate: EventPredicate

    def __str__(self) -> str:
        return self.name


@dataclass(frozen=True, slots=True)
class Not(LtlFormula):
    child: LtlFormula

    def __str__(self) -> str:
        return f"!({self.child})"


@dataclass(frozen=True, slots=True)
class And(LtlFormula):
    left: LtlFormula
    right: LtlFormula

    def __str__(self) -> str:
        return f"({self.left} & {self.right})"


@dataclass(frozen=True, slots=True)
class Or(LtlFormula):
    left: LtlFormula
    right: LtlFormula

    def __str__(self) -> str:
        return f"({self.left} | {self.right})"


@dataclass(frozen=True, slots=True)
class Implies(LtlFormula):
    antecedent: LtlFormula
    consequent: LtlFormula

    def __str__(self) -> str:
        return f"({self.antecedent} -> {self.consequent})"


@dataclass(frozen=True, slots=True)
class Next(LtlFormula):
    """Strong Next (X): requires t + 1 < n and child holds at t + 1."""

    child: LtlFormula

    def __str__(self) -> str:
        return f"X({self.child})"


@dataclass(frozen=True, slots=True)
class WeakNext(LtlFormula):
    """Weak Next (N): holds if t + 1 == n or child holds at t + 1."""

    child: LtlFormula

    def __str__(self) -> str:
        return f"N({self.child})"


@dataclass(frozen=True, slots=True)
class Eventually(LtlFormula):
    """Future Eventually (F): child holds at some k in [t, n - 1]."""

    child: LtlFormula

    def __str__(self) -> str:
        return f"F({self.child})"


@dataclass(frozen=True, slots=True)
class Always(LtlFormula):
    """Future Always (G): child holds for all k in [t, n - 1]."""

    child: LtlFormula

    def __str__(self) -> str:
        return f"G({self.child})"


@dataclass(frozen=True, slots=True)
class Until(LtlFormula):
    """Strong Until (U): right holds at some k >= t and left holds on [t, k)."""

    left: LtlFormula
    right: LtlFormula

    def __str__(self) -> str:
        return f"({self.left} U {self.right})"


@dataclass(frozen=True, slots=True)
class Release(LtlFormula):
    """Weak Release (R): dual of Until, !( (!left) U (!right) )."""

    left: LtlFormula
    right: LtlFormula

    def __str__(self) -> str:
        return f"({self.left} R {self.right})"


@dataclass(frozen=True, slots=True)
class Previously(LtlFormula):
    """Past-time Previously (Y): t > 0 and child held at t - 1."""

    child: LtlFormula

    def __str__(self) -> str:
        return f"Y({self.child})"


@dataclass(frozen=True, slots=True)
class Once(LtlFormula):
    """Past-time Once (O): child held at some k in [0, t]."""

    child: LtlFormula

    def __str__(self) -> str:
        return f"O({self.child})"


@dataclass(frozen=True, slots=True)
class Historically(LtlFormula):
    """Past-time Historically (H): child held for all k in [0, t]."""

    child: LtlFormula

    def __str__(self) -> str:
        return f"H({self.child})"


@dataclass(frozen=True, slots=True)
class LtlEvaluationResult:
    """Outcome of evaluating an LTL_f formula over a finite ExecutionTrace."""

    formula_str: str
    satisfied: bool
    failing_step: int | None
    witness: str


def _eval_empty(formula: LtlFormula) -> bool:
    """Exact empty-trace (n = 0) boundary evaluation for LTL_f."""
    if isinstance(formula, Atom | Next | Eventually | Until | Previously | Once):
        return False
    if isinstance(formula, WeakNext | Always | Release | Historically):
        return True
    if isinstance(formula, Not):
        return not _eval_empty(formula.child)
    if isinstance(formula, And):
        return _eval_empty(formula.left) and _eval_empty(formula.right)
    if isinstance(formula, Or):
        return _eval_empty(formula.left) or _eval_empty(formula.right)
    if isinstance(formula, Implies):
        return (not _eval_empty(formula.antecedent)) or _eval_empty(formula.consequent)
    raise TypeError(f"Unsupported LTL_f node: {type(formula).__name__}")


def _eval_dp(formula: LtlFormula, events: tuple[TrajectoryEvent, ...]) -> list[bool]:
    """Bottom-up O(|phi| * n) DP returning truth vector `dp[t]` for t in [0, n - 1]."""
    n = len(events)
    if isinstance(formula, Atom):
        return [bool(formula.predicate(ev)) for ev in events]

    if isinstance(formula, Not):
        child = _eval_dp(formula.child, events)
        return [not v for v in child]

    if isinstance(formula, And):
        left = _eval_dp(formula.left, events)
        right = _eval_dp(formula.right, events)
        return [a and b for a, b in zip(left, right, strict=True)]

    if isinstance(formula, Or):
        left = _eval_dp(formula.left, events)
        right = _eval_dp(formula.right, events)
        return [a or b for a, b in zip(left, right, strict=True)]

    if isinstance(formula, Implies):
        ant = _eval_dp(formula.antecedent, events)
        con = _eval_dp(formula.consequent, events)
        return [(not a) or b for a, b in zip(ant, con, strict=True)]

    if isinstance(formula, Next):
        child = _eval_dp(formula.child, events)
        return [child[t + 1] if t + 1 < n else False for t in range(n)]

    if isinstance(formula, WeakNext):
        child = _eval_dp(formula.child, events)
        return [child[t + 1] if t + 1 < n else True for t in range(n)]

    if isinstance(formula, Eventually):
        child = _eval_dp(formula.child, events)
        dp = [False] * n
        running = False
        for t in range(n - 1, -1, -1):
            running = child[t] or running
            dp[t] = running
        return dp

    if isinstance(formula, Always):
        child = _eval_dp(formula.child, events)
        dp = [False] * n
        running = True
        for t in range(n - 1, -1, -1):
            running = child[t] and running
            dp[t] = running
        return dp

    if isinstance(formula, Until):
        left = _eval_dp(formula.left, events)
        right = _eval_dp(formula.right, events)
        dp = [False] * n
        for t in range(n - 1, -1, -1):
            nxt = dp[t + 1] if t + 1 < n else False
            dp[t] = right[t] or (left[t] and nxt)
        return dp

    if isinstance(formula, Release):
        left = _eval_dp(formula.left, events)
        right = _eval_dp(formula.right, events)
        dp = [False] * n
        for t in range(n - 1, -1, -1):
            nxt = dp[t + 1] if t + 1 < n else True
            dp[t] = right[t] and (left[t] or nxt)
        return dp

    if isinstance(formula, Previously):
        child = _eval_dp(formula.child, events)
        return [child[t - 1] if t > 0 else False for t in range(n)]

    if isinstance(formula, Once):
        child = _eval_dp(formula.child, events)
        dp = [False] * n
        running = False
        for t in range(n):
            running = running or child[t]
            dp[t] = running
        return dp

    if isinstance(formula, Historically):
        child = _eval_dp(formula.child, events)
        dp = [False] * n
        running = True
        for t in range(n):
            running = running and child[t]
            dp[t] = running
        return dp

    raise TypeError(f"Unsupported LTL_f node: {type(formula).__name__}")


def evaluate_ltlf(formula: LtlFormula, trace: ExecutionTrace) -> LtlEvaluationResult:
    """Evaluate `formula` at step 0 over finite `trace` with earliest-step failure witness."""
    events = trace.events
    formula_str = str(formula)
    if not events:
        ok = _eval_empty(formula)
        return LtlEvaluationResult(
            formula_str=formula_str,
            satisfied=ok,
            failing_step=None if ok else 0,
            witness="" if ok else f"Empty trajectory violated {formula_str}",
        )

    dp = _eval_dp(formula, events)
    if dp[0]:
        return LtlEvaluationResult(
            formula_str=formula_str,
            satisfied=True,
            failing_step=None,
            witness="",
        )

    # Identify the earliest actionable counterexample step for common top-level safety patterns
    failing_step = 0
    if isinstance(formula, Always):
        inner = _eval_dp(formula.child, events)
        for idx, ok in enumerate(inner):
            if not ok:
                failing_step = idx
                break
    elif isinstance(formula, Until):
        left = _eval_dp(formula.left, events)
        right = _eval_dp(formula.right, events)
        for idx in range(len(events)):
            if not left[idx] and not right[idx]:
                failing_step = idx
                break
        else:
            failing_step = len(events) - 1

    ev = events[failing_step]
    witness = (
        f"Formula {formula_str} failed at step {failing_step} "
        f"(call={ev.label!r}, is_error={ev.is_error})"
    )
    return LtlEvaluationResult(
        formula_str=formula_str,
        satisfied=False,
        failing_step=failing_step,
        witness=witness,
    )
