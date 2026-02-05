"""Deterministic JSON-RPC request matcher with sequential cursors and closest-candidate diffs."""

from __future__ import annotations

import difflib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from pytest_mcp.protocol.jsonrpc import JsonObject, JsonRpcRequest, JsonValue
from pytest_mcp.vcr.cassette import CassetteInteraction

MatchMode = Literal["exact", "subset", "ignore_fields"]


@dataclass(frozen=True, slots=True)
class MatcherConfig:
    """Request matching policy for cassette replay."""

    mode: MatchMode = "exact"
    ignore_fields: frozenset[str] = field(default_factory=frozenset)


def _strip_ignored(value: JsonValue, ignored: frozenset[str]) -> JsonValue:
    if not ignored:
        return value
    if isinstance(value, dict):
        return {k: _strip_ignored(v, ignored) for k, v in value.items() if k not in ignored}
    if isinstance(value, list):
        return [_strip_ignored(item, ignored) for item in value]
    return value


def _is_subset(needle: JsonValue, haystack: JsonValue) -> bool:
    if isinstance(needle, dict):
        if not isinstance(haystack, dict):
            return False
        return all(k in haystack and _is_subset(v, haystack[k]) for k, v in needle.items())
    if isinstance(needle, list):
        if not isinstance(haystack, list) or len(needle) != len(haystack):
            return False
        return all(_is_subset(a, b) for a, b in zip(needle, haystack, strict=True))
    return needle == haystack


def _params_match(
    recorded: JsonObject | None,
    incoming: JsonObject | None,
    config: MatcherConfig,
) -> bool:
    rec_clean = _strip_ignored(recorded or {}, config.ignore_fields)
    inc_clean = _strip_ignored(incoming or {}, config.ignore_fields)
    if config.mode == "subset":
        # Incoming request must contain all recorded keys/values (or vice versa for partial match)
        return _is_subset(rec_clean, inc_clean) or _is_subset(inc_clean, rec_clean)
    return rec_clean == inc_clean


class RequestMatcher:
    """Stateful sequential matcher over recorded CassetteInteractions."""

    def __init__(
        self,
        interactions: Sequence[CassetteInteraction],
        *,
        config: MatcherConfig | None = None,
    ) -> None:
        self._interactions = list(interactions)
        self._config = config or MatcherConfig()
        self._used: set[int] = set()

    def match(self, request: JsonRpcRequest) -> CassetteInteraction | None:
        """Return the next unused matching interaction in sequential order, or None."""
        for idx, interaction in enumerate(self._interactions):
            if idx in self._used:
                continue
            if interaction.method != request.method:
                continue
            if _params_match(interaction.params, request.params, self._config):
                self._used.add(idx)
                return interaction
        return None

    def format_closest_mismatch(self, request: JsonRpcRequest) -> str:
        """Produce a readable unified diff against the closest recorded interaction."""
        candidates = [
            it for idx, it in enumerate(self._interactions) if idx not in self._used
        ] or self._interactions
        if not candidates:
            return (
                f"No recorded interactions exist in cassette "
                f"(incoming: method={request.method!r}, params={request.params!r})."
            )

        incoming_str = json.dumps(
            {"method": request.method, "params": request.params},
            indent=2,
            sort_keys=True,
        )
        best_ratio = -1.0
        best_candidate = candidates[0]
        best_str = ""
        for cand in candidates:
            cand_str = json.dumps(
                {"method": cand.method, "params": cand.params},
                indent=2,
                sort_keys=True,
            )
            ratio = difflib.SequenceMatcher(None, cand_str, incoming_str).ratio()
            if cand.method == request.method:
                ratio += 0.25
            if ratio > best_ratio:
                best_ratio = ratio
                best_candidate = cand
                best_str = cand_str

        diff = "".join(
            difflib.unified_diff(
                best_str.splitlines(keepends=True),
                incoming_str.splitlines(keepends=True),
                fromfile=f"recorded[seq={best_candidate.seq}]",
                tofile="incoming",
            )
        )
        return (
            f"Unrecorded MCP call: method={request.method!r} did not match any remaining "
            f"recorded interaction.\nClosest recorded candidate (seq={best_candidate.seq}):\n{diff}"
        )
