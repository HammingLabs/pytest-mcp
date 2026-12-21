"""Multi-tokenizer accounting and multi-turn context-window tax calculations."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

import tiktoken

from pytest_mcp.protocol.jsonrpc import JsonObject
from pytest_mcp.protocol.mcp_types import McpServerSnapshot, McpToolDefinition

TokenizerName = Literal["o200k_base", "cl100k_base", "claude_est", "llama3_est"]
ProviderName = Literal["openai", "anthropic", "raw"]

# Calibrated empirical ratios relative to tiktoken BPE encodings on JSON Schema corpora.
# Clearly labeled as estimators (never claiming exact proprietary server tokenization).
_CLAUDE_O200K_RATIO = 1.12
_LLAMA3_CL100K_RATIO = 1.04

# Per-tool and per-server framing tokens injected by provider tool-use API envelopes.
_PROVIDER_FRAMING: dict[ProviderName, tuple[int, int]] = {
    "openai": (24, 12),  # (server_overhead, per_tool_overhead)
    "anthropic": (36, 18),
    "raw": (0, 0),
}

DEFAULT_MULTI_TURN_HORIZONS: tuple[int, ...] = (1, 5, 10, 20)


@lru_cache(maxsize=4)
def _get_tiktoken_encoding(name: str) -> tiktoken.Encoding:
    return tiktoken.get_encoding(name)


@lru_cache(maxsize=4096)
def count_tokens(text: str, tokenizer: TokenizerName = "o200k_base") -> int:
    """Count tokens for text using exact tiktoken BPE or calibrated estimator."""
    if not text:
        return 0
    if tokenizer == "o200k_base":
        return len(_get_tiktoken_encoding("o200k_base").encode(text, disallowed_special=()))
    if tokenizer == "cl100k_base":
        return len(_get_tiktoken_encoding("cl100k_base").encode(text, disallowed_special=()))
    if tokenizer == "claude_est":
        base = len(_get_tiktoken_encoding("o200k_base").encode(text, disallowed_special=()))
        return max(1, round(base * _CLAUDE_O200K_RATIO))
    if tokenizer == "llama3_est":
        base = len(_get_tiktoken_encoding("cl100k_base").encode(text, disallowed_special=()))
        return max(1, round(base * _LLAMA3_CL100K_RATIO))
    raise ValueError(f"Unsupported tokenizer: {tokenizer}")


def compact_json(value: object) -> str:
    """Serialize a JSON structure in compact canonical wire format for token accounting."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


@dataclass(frozen=True, slots=True)
class ToolTokenBreakdown:
    """Per-tool token breakdown across name, description, input schema, and framing."""

    tool_name: str
    name_tokens: int
    description_tokens: int
    schema_tokens: int
    framing_tokens: int
    tokenizer: TokenizerName

    @property
    def total_tokens(self) -> int:
        return self.name_tokens + self.description_tokens + self.schema_tokens + self.framing_tokens

    def to_dict(self) -> JsonObject:
        return {
            "tool_name": self.tool_name,
            "name_tokens": self.name_tokens,
            "description_tokens": self.description_tokens,
            "schema_tokens": self.schema_tokens,
            "framing_tokens": self.framing_tokens,
            "total_tokens": self.total_tokens,
            "tokenizer": self.tokenizer,
        }


@dataclass(frozen=True, slots=True)
class ServerTokenReport:
    """Full context-window token accounting for an MCP server manifest."""

    server_name: str
    tokenizer: TokenizerName
    provider: ProviderName
    tool_count: int
    server_framing_tokens: int
    tools: tuple[ToolTokenBreakdown, ...]
    multi_turn_tax: dict[int, int]
    cross_tokenizer_totals: dict[str, int]

    @property
    def total_tokens(self) -> int:
        return self.server_framing_tokens + sum(t.total_tokens for t in self.tools)

    @property
    def description_tokens(self) -> int:
        return sum(t.description_tokens for t in self.tools)

    @property
    def schema_tokens(self) -> int:
        return sum(t.schema_tokens for t in self.tools)

    def to_dict(self) -> JsonObject:
        return {
            "server_name": self.server_name,
            "tokenizer": self.tokenizer,
            "provider": self.provider,
            "tool_count": self.tool_count,
            "server_framing_tokens": self.server_framing_tokens,
            "total_tokens": self.total_tokens,
            "description_tokens": self.description_tokens,
            "schema_tokens": self.schema_tokens,
            "multi_turn_tax": {str(k): v for k, v in self.multi_turn_tax.items()},
            "cross_tokenizer_totals": dict(self.cross_tokenizer_totals),
            "tools": [t.to_dict() for t in self.tools],
        }


def measure_tool_tokens(
    tool: McpToolDefinition,
    *,
    tokenizer: TokenizerName = "o200k_base",
    provider: ProviderName = "openai",
) -> ToolTokenBreakdown:
    """Measure exact token footprint of a single MCP tool definition."""
    _, per_tool_framing = _PROVIDER_FRAMING[provider]
    name_toks = count_tokens(tool.name, tokenizer)
    desc_toks = count_tokens(tool.description or "", tokenizer)
    schema_toks = count_tokens(compact_json(tool.input_schema), tokenizer)
    return ToolTokenBreakdown(
        tool_name=tool.name,
        name_tokens=name_toks,
        description_tokens=desc_toks,
        schema_tokens=schema_toks,
        framing_tokens=per_tool_framing,
        tokenizer=tokenizer,
    )


def measure_server_tokens(
    snapshot: McpServerSnapshot,
    *,
    tokenizer: TokenizerName = "o200k_base",
    provider: ProviderName = "openai",
    horizons: tuple[int, ...] = DEFAULT_MULTI_TURN_HORIZONS,
) -> ServerTokenReport:
    """Compute per-tool, server-total, cross-tokenizer, and multi-turn token tax."""
    server_framing, _ = _PROVIDER_FRAMING[provider]
    breakdowns = tuple(
        measure_tool_tokens(tool, tokenizer=tokenizer, provider=provider) for tool in snapshot.tools
    )
    total = server_framing + sum(b.total_tokens for b in breakdowns)
    multi_turn = {turns: total * turns for turns in horizons}

    all_tokenizers: tuple[TokenizerName, ...] = (
        "o200k_base",
        "cl100k_base",
        "claude_est",
        "llama3_est",
    )
    cross_totals: dict[str, int] = {}
    for tok_name in all_tokenizers:
        if tok_name == tokenizer:
            cross_totals[tok_name] = total
        else:
            cross_totals[tok_name] = server_framing + sum(
                measure_tool_tokens(t, tokenizer=tok_name, provider=provider).total_tokens
                for t in snapshot.tools
            )

    return ServerTokenReport(
        server_name=snapshot.server_name,
        tokenizer=tokenizer,
        provider=provider,
        tool_count=len(snapshot.tools),
        server_framing_tokens=server_framing,
        tools=breakdowns,
        multi_turn_tax=multi_turn,
        cross_tokenizer_totals=cross_totals,
    )
