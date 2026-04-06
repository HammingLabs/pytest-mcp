"""Deterministic chaos trigger predicates and fault schedules."""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from pytest_mcp.errors import ChaosInjectionError


@runtime_checkable
class FaultTrigger(Protocol):
    """Deterministic trigger evaluated on every matching MCP call."""

    def should_fire(self, *, tool_call_index: int, global_call_index: int) -> bool:
        """Return True if the associated fault should fire on this 1-indexed call."""
        ...

    def reset(self) -> None:
        """Reset any internal deterministic PRNG state."""
        ...


@dataclass(frozen=True, slots=True)
class AtCall:
    """Fire once on the exact 1-indexed call to the matched tool/method."""

    call_number: int

    def __post_init__(self) -> None:
        if self.call_number < 1:
            raise ChaosInjectionError("AtCall.call_number must be >= 1")

    def should_fire(self, *, tool_call_index: int, global_call_index: int) -> bool:
        _ = global_call_index
        return tool_call_index == self.call_number

    def reset(self) -> None:
        return None


@dataclass(frozen=True, slots=True)
class GlobalCall:
    """Fire once on the exact 1-indexed global MCP request number."""

    call_number: int

    def __post_init__(self) -> None:
        if self.call_number < 1:
            raise ChaosInjectionError("GlobalCall.call_number must be >= 1")

    def should_fire(self, *, tool_call_index: int, global_call_index: int) -> bool:
        _ = tool_call_index
        return global_call_index == self.call_number

    def reset(self) -> None:
        return None


@dataclass(frozen=True, slots=True)
class EveryN:
    """Fire periodically whenever `(tool_call_index - offset) % period == 0`."""

    period: int
    offset: int = 0

    def __post_init__(self) -> None:
        if self.period < 1:
            raise ChaosInjectionError("EveryN.period must be >= 1")

    def should_fire(self, *, tool_call_index: int, global_call_index: int) -> bool:
        _ = global_call_index
        return tool_call_index > self.offset and (tool_call_index - self.offset) % self.period == 0

    def reset(self) -> None:
        return None


@dataclass(frozen=True, slots=True)
class Always:
    """Fire on every matching call."""

    def should_fire(self, *, tool_call_index: int, global_call_index: int) -> bool:
        _ = (tool_call_index, global_call_index)
        return True

    def reset(self) -> None:
        return None


class SeededProb:
    """Fire with probability `p` using an isolated deterministic `random.Random(seed)`."""

    def __init__(self, probability: float, *, seed: int = 0) -> None:
        if not 0.0 <= probability <= 1.0:
            raise ChaosInjectionError("SeededProb probability must be in [0.0, 1.0]")
        self.probability = probability
        self.seed = seed
        self._rng = random.Random(seed)  # noqa: S311

    def should_fire(self, *, tool_call_index: int, global_call_index: int) -> bool:
        _ = (tool_call_index, global_call_index)
        return self._rng.random() < self.probability

    def reset(self) -> None:
        self._rng = random.Random(self.seed)  # noqa: S311
