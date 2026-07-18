"""1,000+ Hypothesis cross-checks comparing O(|phi|*n) LTL_f DP against a naive recursive oracle."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from pytest_mcp.invariants.ltl import (
    Always,
    And,
    Atom,
    Eventually,
    Historically,
    Implies,
    LtlFormula,
    Next,
    Not,
    Once,
    Or,
    Previously,
    Release,
    Until,
    WeakNext,
    evaluate_ltlf,
)
from pytest_mcp.invariants.trace import ExecutionTrace, TrajectoryEvent


def _oracle_eval(formula: LtlFormula, events: tuple[TrajectoryEvent, ...], t: int) -> bool:
    """Independent recursive textbook LTL_f specification oracle (De Giacomo & Vardi 2013)."""
    n = len(events)
    if n == 0:
        if isinstance(formula, Atom | Next | Eventually | Until | Previously | Once):
            return False
        if isinstance(formula, WeakNext | Always | Release | Historically):
            return True
        if isinstance(formula, Not):
            return not _oracle_eval(formula.child, events, 0)
        if isinstance(formula, And):
            return _oracle_eval(formula.left, events, 0) and _oracle_eval(formula.right, events, 0)
        if isinstance(formula, Or):
            return _oracle_eval(formula.left, events, 0) or _oracle_eval(formula.right, events, 0)
        if isinstance(formula, Implies):
            return (not _oracle_eval(formula.antecedent, events, 0)) or _oracle_eval(
                formula.consequent, events, 0
            )
        raise TypeError(type(formula))

    if isinstance(formula, Atom):
        return bool(formula.predicate(events[t]))
    if isinstance(formula, Not):
        return not _oracle_eval(formula.child, events, t)
    if isinstance(formula, And):
        return _oracle_eval(formula.left, events, t) and _oracle_eval(formula.right, events, t)
    if isinstance(formula, Or):
        return _oracle_eval(formula.left, events, t) or _oracle_eval(formula.right, events, t)
    if isinstance(formula, Implies):
        return (not _oracle_eval(formula.antecedent, events, t)) or _oracle_eval(
            formula.consequent, events, t
        )
    if isinstance(formula, Next):
        return (t + 1 < n) and _oracle_eval(formula.child, events, t + 1)
    if isinstance(formula, WeakNext):
        return (t + 1 >= n) or _oracle_eval(formula.child, events, t + 1)
    if isinstance(formula, Eventually):
        return any(_oracle_eval(formula.child, events, k) for k in range(t, n))
    if isinstance(formula, Always):
        return all(_oracle_eval(formula.child, events, k) for k in range(t, n))
    if isinstance(formula, Until):
        return any(
            _oracle_eval(formula.right, events, k)
            and all(_oracle_eval(formula.left, events, j) for j in range(t, k))
            for k in range(t, n)
        )
    if isinstance(formula, Release):
        # Exact duality definition: phi R psi == !( (!phi) U (!psi) )
        return not _oracle_eval(Until(Not(formula.left), Not(formula.right)), events, t)
    if isinstance(formula, Previously):
        return (t > 0) and _oracle_eval(formula.child, events, t - 1)
    if isinstance(formula, Once):
        return any(_oracle_eval(formula.child, events, k) for k in range(0, t + 1))
    if isinstance(formula, Historically):
        return all(_oracle_eval(formula.child, events, k) for k in range(0, t + 1))
    raise TypeError(type(formula))


_ATOM_A = Atom("A", lambda e: e.tool_name == "A")
_ATOM_B = Atom("B", lambda e: e.tool_name == "B")
_ATOM_ERR = Atom("ERR", lambda e: e.is_error)


def _formula_strategy() -> st.SearchStrategy[LtlFormula]:
    leaves: st.SearchStrategy[LtlFormula] = st.sampled_from([_ATOM_A, _ATOM_B, _ATOM_ERR])

    def _extend(children: st.SearchStrategy[LtlFormula]) -> st.SearchStrategy[LtlFormula]:
        return st.one_of(
            st.builds(Not, children),
            st.builds(And, children, children),
            st.builds(Or, children, children),
            st.builds(Implies, children, children),
            st.builds(Next, children),
            st.builds(WeakNext, children),
            st.builds(Eventually, children),
            st.builds(Always, children),
            st.builds(Until, children, children),
            st.builds(Release, children, children),
            st.builds(Previously, children),
            st.builds(Once, children),
            st.builds(Historically, children),
        )

    return st.recursive(leaves, _extend, max_leaves=6)


_TRACE_STRATEGY = st.lists(
    st.tuples(st.sampled_from(["A", "B", "C"]), st.booleans()),
    min_size=0,
    max_size=10,
)


@settings(max_examples=1000, deadline=None)
@given(formula=_formula_strategy(), raw_trace=_TRACE_STRATEGY)
def test_ltlf_dp_matches_recursive_oracle_1000_cases(
    formula: LtlFormula,
    raw_trace: list[tuple[str, bool]],
) -> None:
    events = tuple(
        TrajectoryEvent(
            step=idx,
            method="tools/call",
            tool_name=name,
            arguments={},
            is_error=is_err,
        )
        for idx, (name, is_err) in enumerate(raw_trace)
    )
    trace = ExecutionTrace(events)
    dp_res = evaluate_ltlf(formula, trace)
    oracle_ok = _oracle_eval(formula, events, 0)
    assert dp_res.satisfied == oracle_ok
