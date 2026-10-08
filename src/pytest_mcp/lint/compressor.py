"""Deterministic 4-pass lossless JSON Schema compressor with Pass 5 equivalence gate."""

from __future__ import annotations

import copy
import difflib
import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass

from jsonschema import Draft202012Validator

from pytest_mcp.errors import SchemaCompressionError
from pytest_mcp.lint.tokenizers import (
    ProviderName,
    TokenizerName,
    compact_json,
    count_tokens,
    measure_server_tokens,
)
from pytest_mcp.protocol.jsonrpc import JsonObject, JsonValue
from pytest_mcp.protocol.mcp_types import McpServerSnapshot, McpToolDefinition

_WS_RE = re.compile(r"[ \t]{2,}")
_BLANK_LINES_RE = re.compile(r"\n{3,}")


@dataclass(frozen=True, slots=True)
class ToolCompressionStats:
    """Before/after token stats for one compressed tool."""

    tool_name: str
    original_tokens: int
    compressed_tokens: int
    passes_applied: tuple[str, ...]
    equivalence_samples_checked: int

    @property
    def tokens_saved(self) -> int:
        return self.original_tokens - self.compressed_tokens


@dataclass(frozen=True, slots=True)
class CompressionResult:
    """Lossless schema compression output for an entire MCP server snapshot."""

    original_snapshot: McpServerSnapshot
    compressed_snapshot: McpServerSnapshot
    tokenizer: TokenizerName
    original_tokens: int
    compressed_tokens: int
    tool_stats: tuple[ToolCompressionStats, ...]
    unified_diff: str

    @property
    def tokens_saved(self) -> int:
        return self.original_tokens - self.compressed_tokens

    @property
    def reduction_pct(self) -> float:
        if self.original_tokens == 0:
            return 0.0
        return (self.tokens_saved / self.original_tokens) * 100.0


_SCHEMA_MAP_KEYS: frozenset[str] = frozenset(
    {"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"}
)


def _strip_metadata(node: JsonValue, *, is_map_container: bool = False) -> tuple[JsonValue, bool]:
    """Pass 1: Strip validation-inert metadata ($schema, title, $comment) and whitespace."""
    if isinstance(node, list):
        changed = False
        out_list: list[JsonValue] = []
        for item in node:
            new_item, item_changed = _strip_metadata(item, is_map_container=False)
            out_list.append(new_item)
            changed = changed or item_changed
        return out_list, changed

    if not isinstance(node, dict):
        return node, False

    changed = False
    out: JsonObject = {}
    for key, val in node.items():
        if not is_map_container and key in {"$schema", "title", "$comment"}:
            changed = True
            continue
        if not is_map_container and key == "description" and isinstance(val, str):
            compact_desc = _BLANK_LINES_RE.sub("\n\n", _WS_RE.sub(" ", val)).strip()
            if compact_desc != val:
                changed = True
            out[key] = compact_desc
            continue
        child_is_map = (not is_map_container) and (key in _SCHEMA_MAP_KEYS)
        new_val, val_changed = _strip_metadata(val, is_map_container=child_is_map)
        out[key] = new_val
        changed = changed or val_changed
    return out, changed


def _collapse_nullable_unions(node: JsonValue) -> tuple[JsonValue, bool]:
    """Pass 2: Collapse Pydantic `anyOf/oneOf: [{type: T}, {type: 'null'}]` to Draft 2020-12."""
    if isinstance(node, list):
        changed = False
        out_list: list[JsonValue] = []
        for item in node:
            new_item, item_changed = _collapse_nullable_unions(item)
            out_list.append(new_item)
            changed = changed or item_changed
        return out_list, changed

    if not isinstance(node, dict):
        return node, False

    changed = False
    working: JsonObject = {}
    for key, val in node.items():
        new_val, val_changed = _collapse_nullable_unions(val)
        working[key] = new_val
        changed = changed or val_changed

    for union_key in ("anyOf", "oneOf"):
        branches = working.get(union_key)
        if not isinstance(branches, list) or len(branches) != 2:
            continue
        null_branches = [
            b for b in branches if isinstance(b, dict) and b.get("type") == "null" and len(b) == 1
        ]
        other_branches = [
            b
            for b in branches
            if isinstance(b, dict) and not (b.get("type") == "null" and len(b) == 1)
        ]
        if len(null_branches) != 1 or len(other_branches) != 1:
            continue

        branch = other_branches[0]
        branch_type = branch.get("type")
        if not isinstance(branch_type, str):
            continue
        branch_keys = set(branch.keys())
        # Never collapse if branch contains type-agnostic keywords (`enum`, `const`, combinators)
        # that would erroneously reject `null` after merging into `{"type": [T, "null"]}`.
        if branch_keys & {"enum", "const", "anyOf", "oneOf", "allOf", "not", "$ref"}:
            continue
        # Only collapse cleanly when branch keys do not collide with outer keys
        outer_keys = set(working.keys()) - {union_key}
        if outer_keys & branch_keys:
            continue
        # Avoid altering validation if outer node already has type/enum/const constraints
        if outer_keys & {"type", "enum", "const", "anyOf", "oneOf", "allOf", "not"}:
            continue

        merged: JsonObject = {k: v for k, v in working.items() if k != union_key}
        for bk, bv in branch.items():
            if bk == "type":
                merged["type"] = [branch_type, "null"]
            else:
                merged[bk] = bv
        return merged, True

    return working, changed


def _collect_refs(node: JsonValue, out: set[str]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str):
            out.add(ref)
        for v in node.values():
            _collect_refs(v, out)
    elif isinstance(node, list):
        for item in node:
            _collect_refs(item, out)


def _prune_unused_defs(schema: JsonObject) -> tuple[JsonObject, bool]:
    """Pass 3: Remove unreferenced entries from `$defs` and `definitions`."""
    out = copy.deepcopy(schema)
    changed = False
    for defs_key in ("$defs", "definitions"):
        raw_defs = out.get(defs_key)
        if not isinstance(raw_defs, dict):
            continue
        root_without = {k: v for k, v in out.items() if k != defs_key}
        reachable: set[str] = set()
        queue: set[str] = set()
        _collect_refs(root_without, queue)
        prefix = f"#/{defs_key}/"
        while queue:
            ref = queue.pop()
            if not ref.startswith(prefix):
                continue
            name = ref[len(prefix) :].split("/", 1)[0]
            if name in reachable or name not in raw_defs:
                continue
            reachable.add(name)
            _collect_refs(raw_defs[name], queue)

        pruned = {k: v for k, v in raw_defs.items() if k in reachable}
        if len(pruned) != len(raw_defs):
            changed = True
            if pruned:
                out[defs_key] = pruned
            else:
                del out[defs_key]
    return out, changed


def _hoist_repeated_subschemas(
    schema: JsonObject,
    *,
    tokenizer: TokenizerName,
    min_tokens: int = 35,
) -> tuple[JsonObject, bool]:
    """Pass 4: Deduplicate identical repeated subschemas inside a single tool via `$defs`/`$ref`."""
    counts: Counter[str] = Counter()
    by_canon: dict[str, JsonObject] = {}

    def _scan(node: JsonValue, is_root: bool, in_defs: bool) -> None:
        if isinstance(node, list):
            for item in node:
                _scan(item, is_root=False, in_defs=in_defs)
            return
        if not isinstance(node, dict):
            return
        if not is_root and not in_defs and "$ref" not in node and "properties" in node:
            canon = compact_json(node)
            if count_tokens(canon, tokenizer) >= min_tokens:
                counts[canon] += 1
                by_canon[canon] = node
        for k, v in node.items():
            _scan(v, is_root=False, in_defs=in_defs or k in {"$defs", "definitions"})

    _scan(schema, is_root=True, in_defs=False)
    repeated = [canon for canon, cnt in counts.items() if cnt >= 2]
    if not repeated:
        return schema, False

    out = copy.deepcopy(schema)
    existing_defs = out.get("$defs")
    defs_map: JsonObject = dict(existing_defs) if isinstance(existing_defs, dict) else {}
    canon_to_ref: dict[str, str] = {}

    for canon in sorted(repeated):
        digest = hashlib.sha256(canon.encode("utf-8")).hexdigest()[:8]
        def_name = f"Def_{digest}"
        defs_map[def_name] = copy.deepcopy(by_canon[canon])
        canon_to_ref[canon] = f"#/$defs/{def_name}"

    def _rewrite(node: JsonValue, is_root: bool, in_defs: bool) -> JsonValue:
        if isinstance(node, list):
            return [_rewrite(item, is_root=False, in_defs=in_defs) for item in node]
        if not isinstance(node, dict):
            return node
        if not is_root and not in_defs:
            canon = compact_json(node)
            if canon in canon_to_ref:
                return {"$ref": canon_to_ref[canon]}
        return {
            k: _rewrite(v, is_root=False, in_defs=in_defs or k in {"$defs", "definitions"})
            for k, v in node.items()
        }

    rewritten_val = _rewrite(out, is_root=True, in_defs=False)
    assert isinstance(rewritten_val, dict)
    rewritten_val["$defs"] = defs_map
    return rewritten_val, True


def _sample_values_for_schema(
    schema: JsonValue, root: JsonObject, depth: int = 0
) -> tuple[list[JsonValue], list[JsonValue]]:
    """Generate deterministic (valid_samples, invalid_samples) for equivalence verification."""
    if depth > 6 or not isinstance(schema, dict):
        return (["sample"], [None])

    if "$ref" in schema and isinstance(schema["$ref"], str):
        target = _resolve_local_ref(root, schema["$ref"])
        if target is not None:
            return _sample_values_for_schema(target, root, depth + 1)

    if "enum" in schema and isinstance(schema["enum"], list) and schema["enum"]:
        return ([schema["enum"][0]], ["__invalid_enum_sentinel__"])

    if "const" in schema:
        return ([schema["const"]], ["__invalid_const_sentinel__"])

    if "anyOf" in schema and isinstance(schema["anyOf"], list):
        valids: list[JsonValue] = []
        for branch in schema["anyOf"][:3]:
            b_val, _ = _sample_values_for_schema(branch, root, depth + 1)
            valids.extend(b_val[:1])
        return (valids or ["x"], [{"__unexpected_union_sentinel__": True}])

    stype = schema.get("type")
    types = stype if isinstance(stype, list) else ([stype] if isinstance(stype, str) else [])
    valids = []
    for t in types:
        if t == "string":
            valids.append("abc")
        elif t == "integer":
            valids.append(1)
        elif t == "number":
            valids.append(1.5)
        elif t == "boolean":
            valids.append(True)
        elif t == "null":
            valids.append(None)
        elif t == "array":
            item_val, _ = _sample_values_for_schema(schema.get("items", {}), root, depth + 1)
            valids.append([item_val[0]] if item_val else [])
        elif t == "object":
            obj: JsonObject = {}
            props = schema.get("properties")
            req = schema.get("required")
            req_set = set(req) if isinstance(req, list) else set()
            if isinstance(props, dict):
                for pk, pv in props.items():
                    if pk in req_set or len(obj) < 3:
                        pv_val, _ = _sample_values_for_schema(pv, root, depth + 1)
                        if pv_val:
                            obj[pk] = pv_val[0]
            valids.append(obj)

    invalids: list[JsonValue] = []
    if "null" not in types:
        invalids.append(None)
    if "string" not in types:
        invalids.append("wrong-type-str")
    if "integer" not in types and "number" not in types:
        invalids.append(99999)
    if "object" in types:
        req = schema.get("required")
        if isinstance(req, list) and req:
            invalids.append({})
        if schema.get("additionalProperties") is False:
            invalids.append({"__disallowed_extra_prop__": 1})

    return (valids or [{}], invalids or [None])


def _resolve_local_ref(root: JsonObject, ref: str) -> JsonValue | None:
    if not ref.startswith("#/"):
        return None
    curr: JsonValue = root
    for part in ref[2:].split("/"):
        unescaped = part.replace("~1", "/").replace("~0", "~")
        if isinstance(curr, dict) and unescaped in curr:
            curr = curr[unescaped]
        else:
            return None
    return curr


def verify_schema_equivalence(
    original: JsonObject,
    compressed: JsonObject,
    *,
    extra_samples: list[JsonValue] | None = None,
) -> int:
    """Pass 5 gate: Verify original and compressed schemas agree on every generated payload."""
    Draft202012Validator.check_schema(original)
    Draft202012Validator.check_schema(compressed)
    v_orig = Draft202012Validator(original)
    v_comp = Draft202012Validator(compressed)

    valids, invalids = _sample_values_for_schema(original, original)
    samples: list[JsonValue] = [
        *valids,
        *invalids,
        {},
        None,
        "text",
        0,
        True,
        [],
    ]
    if extra_samples:
        samples.extend(extra_samples)

    # Also test toggling each optional/nullable top-level property to None or wrong type
    props = original.get("properties")
    if isinstance(props, dict) and valids and isinstance(valids[0], dict):
        base_obj = valids[0]
        for pk in list(props.keys())[:12]:
            mut_null = dict(base_obj)
            mut_null[pk] = None
            samples.append(mut_null)
            mut_wrong = dict(base_obj)
            mut_wrong[pk] = {"__wrong__": [1, 2, 3]}
            samples.append(mut_wrong)

    for sample in samples:
        orig_ok = v_orig.is_valid(sample)
        comp_ok = v_comp.is_valid(sample)
        if orig_ok != comp_ok:
            raise SchemaCompressionError(
                f"Compression broke JSON Schema equivalence on sample {sample!r}: "
                f"original={orig_ok}, compressed={comp_ok}"
            )
    return len(samples)


def compress_tool_schema(
    tool: McpToolDefinition,
    *,
    tokenizer: TokenizerName = "o200k_base",
    strip_prose_examples: bool = False,
) -> tuple[McpToolDefinition, ToolCompressionStats]:
    """Run all 4 lossless AST passes + Pass 5 equivalence gate on a single MCP tool."""
    orig_toks = count_tokens(compact_json(tool.input_schema), tokenizer) + count_tokens(
        tool.description or "", tokenizer
    )
    passes: list[str] = []

    step1, c1 = _strip_metadata(tool.input_schema)
    assert isinstance(step1, dict)
    if c1:
        passes.append("strip_metadata")

    step2, c2 = _collapse_nullable_unions(step1)
    assert isinstance(step2, dict)
    if c2:
        passes.append("collapse_nullable_unions")

    step3, c3 = _prune_unused_defs(step2)
    if c3:
        passes.append("prune_unused_defs")

    step4, c4 = _hoist_repeated_subschemas(step3, tokenizer=tokenizer)
    if c4:
        passes.append("hoist_repeated_subschemas")

    # Pass 5 equivalence verification gate (fail-closed)
    checked = verify_schema_equivalence(tool.input_schema, step4)

    new_desc = tool.description
    if isinstance(new_desc, str):
        compact_d = _BLANK_LINES_RE.sub("\n\n", _WS_RE.sub(" ", new_desc)).strip()
        if strip_prose_examples:
            # Strip fenced code example blocks only when explicitly requested
            compact_d = re.sub(r"```[\s\S]*?```", "", compact_d).strip()
        if compact_d != new_desc:
            passes.append("normalize_description_whitespace")
            new_desc = compact_d

    compressed_tool = McpToolDefinition(
        name=tool.name,
        description=new_desc,
        input_schema=step4,
        annotations=tool.annotations,
    )
    comp_toks = count_tokens(compact_json(step4), tokenizer) + count_tokens(
        new_desc or "", tokenizer
    )

    return (
        compressed_tool,
        ToolCompressionStats(
            tool_name=tool.name,
            original_tokens=orig_toks,
            compressed_tokens=comp_toks,
            passes_applied=tuple(passes),
            equivalence_samples_checked=checked,
        ),
    )


def compress_snapshot(
    snapshot: McpServerSnapshot,
    *,
    tokenizer: TokenizerName = "o200k_base",
    provider: ProviderName = "openai",
) -> CompressionResult:
    """Losslessly compress all tool schemas in an MCP server snapshot."""
    before_report = measure_server_tokens(snapshot, tokenizer=tokenizer, provider=provider)
    compressed_tools: list[McpToolDefinition] = []
    stats: list[ToolCompressionStats] = []

    for tool in snapshot.tools:
        c_tool, c_stat = compress_tool_schema(tool, tokenizer=tokenizer)
        compressed_tools.append(c_tool)
        stats.append(c_stat)

    compressed_snap = McpServerSnapshot(
        server_name=snapshot.server_name,
        server_version=snapshot.server_version,
        protocol_version=snapshot.protocol_version,
        tools=tuple(compressed_tools),
        sample_responses=snapshot.sample_responses,
    )
    after_report = measure_server_tokens(compressed_snap, tokenizer=tokenizer, provider=provider)

    before_lines = json.dumps(snapshot.to_dict(), indent=2, sort_keys=True).splitlines(
        keepends=True
    )
    after_lines = json.dumps(compressed_snap.to_dict(), indent=2, sort_keys=True).splitlines(
        keepends=True
    )
    diff_text = "".join(
        difflib.unified_diff(
            before_lines,
            after_lines,
            fromfile=f"{snapshot.server_name}.before.json",
            tofile=f"{snapshot.server_name}.after.json",
            n=2,
        )
    )

    return CompressionResult(
        original_snapshot=snapshot,
        compressed_snapshot=compressed_snap,
        tokenizer=tokenizer,
        original_tokens=before_report.total_tokens,
        compressed_tokens=after_report.total_tokens,
        tool_stats=tuple(stats),
        unified_diff=diff_text,
    )
