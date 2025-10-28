"""All 15 static MCP schema & context-window lint rules (MCP001-MCP015)."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Literal

from pytest_mcp.lint.ambiguity import AmbiguousToolPair, find_ambiguous_tool_pairs
from pytest_mcp.lint.tokenizers import (
    ProviderName,
    ServerTokenReport,
    TokenizerName,
    compact_json,
    count_tokens,
    measure_server_tokens,
)
from pytest_mcp.protocol.jsonrpc import JsonObject, JsonValue
from pytest_mcp.protocol.mcp_types import McpServerSnapshot, McpToolDefinition

Severity = Literal["error", "warning", "info"]

_ENUM_HINT_RE = re.compile(
    r"\b(?:one of|valid values|allowed values|must be|choices|options)\s*[:;]?\s*"
    r"(?:`?[A-Za-z0-9_.-]+`?\s*(?:,|/|\bor\b)\s*){1,}`?[A-Za-z0-9_.-]+`?",
    re.IGNORECASE,
)
_BASE64_BLOB_RE = re.compile(r"[A-Za-z0-9+/=]{2048,}")

RULE_METADATA: dict[str, tuple[Severity, str]] = {
    "MCP001": ("error", "Server total tool manifest exceeds context-window token budget."),
    "MCP002": ("warning", "Single tool definition exceeds per-tool token budget."),
    "MCP003": ("warning", "Server exposes too many tools in one manifest."),
    "MCP004": ("warning", "Tool inputSchema nesting depth exceeds recommended maximum."),
    "MCP005": ("warning", "Wide polymorphic anyOf/oneOf union hurts LLM argument accuracy."),
    "MCP006": (
        "info",
        "Verbose Pydantic nullable union can be collapsed to Draft 2020-12 type array.",
    ),
    "MCP007": ("warning", "Verbose tool description prose inflates every turn's context budget."),
    "MCP008": ("warning", "Missing tool or parameter description reduces tool-call accuracy."),
    "MCP009": (
        "info",
        "Parameter prose lists discrete choices without a JSON Schema enum constraint.",
    ),
    "MCP010": (
        "warning",
        "Unconstrained opaque object parameter lacks properties or value schema.",
    ),
    "MCP011": ("info", "Redundant JSON Schema metadata ($schema/auto-title) wastes tokens."),
    "MCP012": ("warning", "Duplicated subschema repeated verbatim instead of hoisted to $defs."),
    "MCP013": ("info", "Unused $defs/definitions entry is never referenced via $ref."),
    "MCP014": ("warning", "Ambiguous near-duplicate tool pair risks LLM tool-routing collisions."),
    "MCP015": ("error", "Sample tool response payload is oversized or contains raw base64 bloat."),
}


@dataclass(frozen=True, slots=True)
class LintConfig:
    """Configurable thresholds for MCP001-MCP015."""

    tokenizer: TokenizerName = "o200k_base"
    provider: ProviderName = "openai"
    max_server_tokens: int = 8_000
    max_tool_tokens: int = 500
    max_tools: int = 25
    max_nesting_depth: int = 4
    max_union_branches: int = 4
    max_description_tokens: int = 180
    min_duplicate_subschema_tokens: int = 40
    ambiguity_threshold: float = 0.65
    max_response_bytes: int = 32 * 1024


@dataclass(frozen=True, slots=True)
class LintFinding:
    """Single actionable lint diagnostic with exact JSON Pointer and token attribution."""

    rule_id: str
    severity: Severity
    tool_name: str
    json_pointer: str
    message: str
    wasted_tokens: int
    remediation: str

    def to_dict(self) -> JsonObject:
        return {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "tool_name": self.tool_name,
            "json_pointer": self.json_pointer,
            "message": self.message,
            "wasted_tokens": self.wasted_tokens,
            "remediation": self.remediation,
        }


@dataclass(frozen=True, slots=True)
class LintReport:
    """Complete audit report for one MCP server snapshot."""

    server_name: str
    token_report: ServerTokenReport
    findings: tuple[LintFinding, ...]
    ambiguous_pairs: tuple[AmbiguousToolPair, ...]

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "warning")

    @property
    def info_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "info")

    @property
    def total_wasted_tokens(self) -> int:
        return sum(f.wasted_tokens for f in self.findings)

    def has_failures(self, fail_on: Literal["error", "warning", "info", "none"]) -> bool:
        if fail_on == "none":
            return False
        if fail_on == "error":
            return self.error_count > 0
        if fail_on == "warning":
            return (self.error_count + self.warning_count) > 0
        return len(self.findings) > 0

    def to_dict(self) -> JsonObject:
        return {
            "server_name": self.server_name,
            "summary": {
                "total_tokens": self.token_report.total_tokens,
                "tool_count": self.token_report.tool_count,
                "errors": self.error_count,
                "warnings": self.warning_count,
                "infos": self.info_count,
                "estimated_wasted_tokens": self.total_wasted_tokens,
            },
            "tokens": self.token_report.to_dict(),
            "findings": [f.to_dict() for f in self.findings],
            "ambiguous_pairs": [p.to_dict() for p in self.ambiguous_pairs],
        }


def _escape_ptr(segment: str) -> str:
    return segment.replace("~", "~0").replace("/", "~1")


def _join_ptr(base: str, *segments: str) -> str:
    out = base
    for seg in segments:
        out = f"{out}/{_escape_ptr(seg)}"
    return out


def _is_pydantic_nullable_union(node: JsonObject) -> bool:
    for key in ("anyOf", "oneOf"):
        branches = node.get(key)
        if not isinstance(branches, list) or len(branches) != 2:
            continue
        null_count = sum(
            1 for b in branches if isinstance(b, dict) and b.get("type") == "null" and len(b) == 1
        )
        non_null = [
            b
            for b in branches
            if isinstance(b, dict) and not (b.get("type") == "null" and len(b) == 1)
        ]
        if null_count == 1 and len(non_null) == 1 and isinstance(non_null[0].get("type"), str):
            return True
    return False


def _normalize_title_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _is_redundant_title(title: str, owner_key: str) -> bool:
    norm_title = _normalize_title_key(title)
    norm_owner = _normalize_title_key(owner_key)
    if not norm_owner:
        return False
    return norm_title == norm_owner or norm_title in {
        f"{norm_owner}input",
        f"{norm_owner}args",
        f"{norm_owner}params",
        f"{norm_owner}schema",
    }


def _collect_refs(node: JsonValue, out: set[str]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str):
            out.add(ref)
        for val in node.values():
            _collect_refs(val, out)
    elif isinstance(node, list):
        for item in node:
            _collect_refs(item, out)


def _walk_schema(
    node: JsonValue,
    *,
    tool_name: str,
    pointer: str,
    owner_key: str,
    depth: int,
    config: LintConfig,
    findings: list[LintFinding],
    max_depth_seen: list[tuple[int, str]],
    subschema_occurrences: dict[str, list[tuple[str, str, int]]],
) -> None:
    if not isinstance(node, dict):
        return

    if depth > max_depth_seen[0][0]:
        max_depth_seen[0] = (depth, pointer)

    # MCP011: Redundant metadata ($schema or auto-generated title)
    if "$schema" in node:
        wasted = count_tokens(compact_json({"$schema": node["$schema"]}), config.tokenizer)
        findings.append(
            LintFinding(
                rule_id="MCP011",
                severity="info",
                tool_name=tool_name,
                json_pointer=_join_ptr(pointer, "$schema"),
                message="Redundant '$schema' URI inside tool inputSchema.",
                wasted_tokens=wasted,
                remediation="Strip '$schema' from per-tool inputSchema payloads.",
            )
        )
    raw_title = node.get("title")
    if isinstance(raw_title, str) and _is_redundant_title(raw_title, owner_key):
        wasted = count_tokens(compact_json({"title": raw_title}), config.tokenizer)
        findings.append(
            LintFinding(
                rule_id="MCP011",
                severity="info",
                tool_name=tool_name,
                json_pointer=_join_ptr(pointer, "title"),
                message=f"Redundant Pydantic-style title '{raw_title}' repeats field name.",
                wasted_tokens=wasted,
                remediation="Remove redundant 'title' metadata from JSON Schema nodes.",
            )
        )

    # MCP005 & MCP006: Polymorphic unions & Pydantic nullable unions
    if _is_pydantic_nullable_union(node):
        findings.append(
            LintFinding(
                rule_id="MCP006",
                severity="info",
                tool_name=tool_name,
                json_pointer=pointer,
                message="Verbose nullable union anyOf/oneOf: [T, null].",
                wasted_tokens=8,
                remediation='Collapse to Draft 2020-12 `{"type": [T, "null"]}`.',
            )
        )
    else:
        for union_key in ("anyOf", "oneOf"):
            branches = node.get(union_key)
            if isinstance(branches, list) and len(branches) >= config.max_union_branches:
                toks = count_tokens(compact_json(branches), config.tokenizer)
                findings.append(
                    LintFinding(
                        rule_id="MCP005",
                        severity="warning",
                        tool_name=tool_name,
                        json_pointer=_join_ptr(pointer, union_key),
                        message=(
                            f"Wide polymorphic '{union_key}' union with {len(branches)} branches "
                            f"(limit: {config.max_union_branches - 1})."
                        ),
                        wasted_tokens=toks // 2,
                        remediation=(
                            "Split polymorphic tools or flatten union into explicit fields."
                        ),
                    )
                )

    # MCP010: Unconstrained opaque object
    node_type = node.get("type")
    is_obj = node_type == "object" or (isinstance(node_type, list) and "object" in node_type)
    if (
        is_obj
        and pointer != "#"
        and "properties" not in node
        and not isinstance(node.get("additionalProperties"), dict)
        and "$ref" not in node
    ):
        findings.append(
            LintFinding(
                rule_id="MCP010",
                severity="warning",
                tool_name=tool_name,
                json_pointer=pointer,
                message=f"Opaque object parameter '{owner_key}' lacks 'properties' schema.",
                wasted_tokens=0,
                remediation="Declare explicit 'properties' or typed 'additionalProperties'.",
            )
        )

    # MCP009: Enum-like prose without `enum`
    raw_desc = node.get("description")
    if (
        isinstance(raw_desc, str)
        and node.get("type") == "string"
        and "enum" not in node
        and "const" not in node
        and _ENUM_HINT_RE.search(raw_desc) is not None
    ):
        findings.append(
            LintFinding(
                rule_id="MCP009",
                severity="info",
                tool_name=tool_name,
                json_pointer=pointer,
                message=f"Parameter '{owner_key}' lists discrete values in prose without 'enum'.",
                wasted_tokens=4,
                remediation="Add an explicit JSON Schema 'enum' array and tighten the description.",
            )
        )

    # Track non-root object subschemas for MCP012 duplicate detection
    if pointer != "#" and is_obj and isinstance(node.get("properties"), dict):
        canon = compact_json(node)
        toks = count_tokens(canon, config.tokenizer)
        if toks >= config.min_duplicate_subschema_tokens:
            digest = hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]
            subschema_occurrences[digest].append((tool_name, pointer, toks))

    # Recurse into child properties, items, and combinators
    props = node.get("properties")
    if isinstance(props, dict):
        for prop_name, prop_schema in props.items():
            prop_ptr = _join_ptr(pointer, "properties", prop_name)
            if isinstance(prop_schema, dict) and not prop_schema.get("description"):
                findings.append(
                    LintFinding(
                        rule_id="MCP008",
                        severity="warning",
                        tool_name=tool_name,
                        json_pointer=prop_ptr,
                        message=f"Parameter '{prop_name}' is missing a 'description'.",
                        wasted_tokens=0,
                        remediation="Add a concise 1-sentence description for this parameter.",
                    )
                )
            _walk_schema(
                prop_schema,
                tool_name=tool_name,
                pointer=prop_ptr,
                owner_key=prop_name,
                depth=depth + 1,
                config=config,
                findings=findings,
                max_depth_seen=max_depth_seen,
                subschema_occurrences=subschema_occurrences,
            )

    if "items" in node:
        _walk_schema(
            node["items"],
            tool_name=tool_name,
            pointer=_join_ptr(pointer, "items"),
            owner_key=f"{owner_key}_item",
            depth=depth + 1,
            config=config,
            findings=findings,
            max_depth_seen=max_depth_seen,
            subschema_occurrences=subschema_occurrences,
        )

    for comb in ("anyOf", "oneOf", "allOf"):
        branches = node.get(comb)
        if isinstance(branches, list):
            for idx, branch in enumerate(branches):
                _walk_schema(
                    branch,
                    tool_name=tool_name,
                    pointer=_join_ptr(pointer, comb, str(idx)),
                    owner_key=owner_key,
                    depth=depth + 1,
                    config=config,
                    findings=findings,
                    max_depth_seen=max_depth_seen,
                    subschema_occurrences=subschema_occurrences,
                )


def _check_unused_defs(
    tool: McpToolDefinition,
    *,
    config: LintConfig,
    findings: list[LintFinding],
) -> None:
    schema = tool.input_schema
    for defs_key in ("$defs", "definitions"):
        raw_defs = schema.get(defs_key)
        if not isinstance(raw_defs, dict) or not raw_defs:
            continue
        # Collect all $ref targets reachable from outside the defs container + transitively inside
        root_without_defs: JsonObject = {k: v for k, v in schema.items() if k != defs_key}
        reachable: set[str] = set()
        queue_refs: set[str] = set()
        _collect_refs(root_without_defs, queue_refs)
        prefix = f"#/{defs_key}/"
        while queue_refs:
            ref = queue_refs.pop()
            if not ref.startswith(prefix):
                continue
            def_name = ref[len(prefix) :].split("/", 1)[0]
            if def_name in reachable or def_name not in raw_defs:
                continue
            reachable.add(def_name)
            _collect_refs(raw_defs[def_name], queue_refs)

        for def_name, def_body in raw_defs.items():
            if def_name not in reachable:
                toks = count_tokens(compact_json({def_name: def_body}), config.tokenizer)
                findings.append(
                    LintFinding(
                        rule_id="MCP013",
                        severity="info",
                        tool_name=tool.name,
                        json_pointer=_join_ptr("#", defs_key, def_name),
                        message=f"Unused '{defs_key}' entry '{def_name}' is never referenced.",
                        wasted_tokens=toks,
                        remediation=f"Prune unreferenced '{def_name}' from '{defs_key}'.",
                    )
                )


def _check_sample_responses(
    snapshot: McpServerSnapshot,
    *,
    config: LintConfig,
    findings: list[LintFinding],
) -> None:
    for tool_name, samples in snapshot.sample_responses.items():
        for idx, sample in enumerate(samples):
            serialized = compact_json(sample)
            byte_len = len(serialized.encode("utf-8"))
            has_base64 = _BASE64_BLOB_RE.search(serialized) is not None
            if byte_len > config.max_response_bytes or has_base64:
                toks = count_tokens(serialized, config.tokenizer)
                reason = "raw base64 blob" if has_base64 else f"{byte_len:,} bytes"
                findings.append(
                    LintFinding(
                        rule_id="MCP015",
                        severity="error",
                        tool_name=tool_name,
                        json_pointer=f"#/sample_responses/{_escape_ptr(tool_name)}/{idx}",
                        message=(
                            f"Oversized sample response ({reason}, ~{toks:,} tokens; "
                            f"limit {config.max_response_bytes:,} bytes)."
                        ),
                        wasted_tokens=max(0, toks - 512),
                        remediation="Paginate responses or return resource URIs instead of blobs.",
                    )
                )


def lint_snapshot(
    snapshot: McpServerSnapshot,
    config: LintConfig | None = None,
) -> LintReport:
    """Run all 15 static rules (MCP001-MCP015) over an MCP server snapshot."""
    cfg = config or LintConfig()
    token_report = measure_server_tokens(snapshot, tokenizer=cfg.tokenizer, provider=cfg.provider)
    findings: list[LintFinding] = []

    # MCP001: Server total token budget
    if token_report.total_tokens > cfg.max_server_tokens:
        findings.append(
            LintFinding(
                rule_id="MCP001",
                severity="error",
                tool_name="*",
                json_pointer="#/tools",
                message=(
                    f"Server manifest consumes {token_report.total_tokens:,} {cfg.tokenizer} "
                    f"tokens (budget: {cfg.max_server_tokens:,})."
                ),
                wasted_tokens=token_report.total_tokens - cfg.max_server_tokens,
                remediation="Run `mcp-lint compress`, tighten prose, or split into scoped servers.",
            )
        )

    # MCP003: Tool count budget
    if len(snapshot.tools) > cfg.max_tools:
        findings.append(
            LintFinding(
                rule_id="MCP003",
                severity="warning",
                tool_name="*",
                json_pointer="#/tools",
                message=(
                    f"Server exposes {len(snapshot.tools)} tools "
                    f"(recommended max: {cfg.max_tools})."
                ),
                wasted_tokens=0,
                remediation="Group tools by domain or use lazy tool loading.",
            )
        )

    subschema_occurrences: dict[str, list[tuple[str, str, int]]] = defaultdict(list)

    for tool, breakdown in zip(snapshot.tools, token_report.tools, strict=True):
        # MCP002: Per-tool token budget
        if breakdown.total_tokens > cfg.max_tool_tokens:
            findings.append(
                LintFinding(
                    rule_id="MCP002",
                    severity="warning",
                    tool_name=tool.name,
                    json_pointer="#",
                    message=(
                        f"Tool '{tool.name}' consumes {breakdown.total_tokens:,} {cfg.tokenizer} "
                        f"tokens (budget: {cfg.max_tool_tokens:,})."
                    ),
                    wasted_tokens=breakdown.total_tokens - cfg.max_tool_tokens,
                    remediation=(
                        "Trim description examples and compress repeated inputSchema nodes."
                    ),
                )
            )

        # MCP007 & MCP008: Tool-level description checks
        if not tool.description or not tool.description.strip():
            findings.append(
                LintFinding(
                    rule_id="MCP008",
                    severity="warning",
                    tool_name=tool.name,
                    json_pointer="#/description",
                    message=f"Tool '{tool.name}' has no description.",
                    wasted_tokens=0,
                    remediation="Provide a concise 1-2 sentence action-oriented description.",
                )
            )
        elif breakdown.description_tokens > cfg.max_description_tokens:
            findings.append(
                LintFinding(
                    rule_id="MCP007",
                    severity="warning",
                    tool_name=tool.name,
                    json_pointer="#/description",
                    message=(
                        f"Tool '{tool.name}' description uses {breakdown.description_tokens:,} "
                        f"tokens (limit: {cfg.max_description_tokens:,})."
                    ),
                    wasted_tokens=breakdown.description_tokens - cfg.max_description_tokens,
                    remediation="Remove long markdown walkthroughs and JSON examples from prose.",
                )
            )

        # Walk inputSchema for MCP004-MCP006, MCP008 (params), and MCP009-MCP012
        max_depth_seen: list[tuple[int, str]] = [(0, "#")]
        _walk_schema(
            tool.input_schema,
            tool_name=tool.name,
            pointer="#",
            owner_key=tool.name,
            depth=0,
            config=cfg,
            findings=findings,
            max_depth_seen=max_depth_seen,
            subschema_occurrences=subschema_occurrences,
        )
        if max_depth_seen[0][0] > cfg.max_nesting_depth:
            findings.append(
                LintFinding(
                    rule_id="MCP004",
                    severity="warning",
                    tool_name=tool.name,
                    json_pointer=max_depth_seen[0][1],
                    message=(
                        f"Tool '{tool.name}' inputSchema reaches nesting depth "
                        f"{max_depth_seen[0][0]} (limit: {cfg.max_nesting_depth})."
                    ),
                    wasted_tokens=0,
                    remediation="Flatten deeply nested parameter objects to <= 4 levels.",
                )
            )

        # MCP013: Unused $defs / definitions
        _check_unused_defs(tool, config=cfg, findings=findings)

    # MCP012: Duplicated subschemas repeated >= 2 times across manifest
    for occs in subschema_occurrences.values():
        if len(occs) >= 2:
            first_tool, first_ptr, toks = occs[0]
            wasted = toks * (len(occs) - 1)
            findings.append(
                LintFinding(
                    rule_id="MCP012",
                    severity="warning",
                    tool_name=first_tool,
                    json_pointer=first_ptr,
                    message=(
                        f"Identical {toks}-token subschema duplicated {len(occs)} times "
                        "across tool manifest."
                    ),
                    wasted_tokens=wasted,
                    remediation="Hoist repeated subschemas into '$defs' and reference via '$ref'.",
                )
            )

    # MCP014: Ambiguous tool pairs
    ambiguous_pairs = find_ambiguous_tool_pairs(snapshot.tools, threshold=cfg.ambiguity_threshold)
    for pair in ambiguous_pairs:
        findings.append(
            LintFinding(
                rule_id="MCP014",
                severity="warning",
                tool_name=f"{pair.tool_a} <-> {pair.tool_b}",
                json_pointer="#/tools",
                message=(
                    f"Near-duplicate tools '{pair.tool_a}' and '{pair.tool_b}' "
                    f"(similarity={pair.score:.2f}: name={pair.name_similarity:.2f}, "
                    f"desc={pair.description_similarity:.2f}, "
                    f"params={pair.parameter_similarity:.2f})."
                ),
                wasted_tokens=0,
                remediation="Merge overlapping tools or sharpen tool names and descriptions.",
            )
        )

    # MCP015: Oversized sample responses
    _check_sample_responses(snapshot, config=cfg, findings=findings)

    return LintReport(
        server_name=snapshot.server_name,
        token_report=token_report,
        findings=tuple(findings),
        ambiguous_pairs=tuple(ambiguous_pairs),
    )
