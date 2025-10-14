"""Deterministic zero-ML pairwise tool ambiguity detector (MCP014)."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from pytest_mcp.protocol.jsonrpc import JsonObject
from pytest_mcp.protocol.mcp_types import McpToolDefinition

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_CAMEL_RE = re.compile(r"([a-z0-9])([A-Z])")
_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "with",
    }
)
# Common CRUD verb synonyms normalized to detect get_X vs fetch_X vs retrieve_X collisions.
_VERB_CANONICAL: dict[str, str] = {
    "fetch": "get",
    "retrieve": "get",
    "read": "get",
    "load": "get",
    "lookup": "get",
    "find": "search",
    "query": "search",
    "remove": "delete",
    "destroy": "delete",
    "erase": "delete",
    "modify": "update",
    "edit": "update",
    "patch": "update",
    "add": "create",
    "insert": "create",
    "new": "create",
}


@dataclass(frozen=True, slots=True)
class AmbiguousToolPair:
    """Pair of tools with high lexical/structural ambiguity for LLM routing."""

    tool_a: str
    tool_b: str
    score: float
    name_similarity: float
    description_similarity: float
    parameter_similarity: float

    def to_dict(self) -> JsonObject:
        return {
            "tool_a": self.tool_a,
            "tool_b": self.tool_b,
            "score": round(self.score, 4),
            "name_similarity": round(self.name_similarity, 4),
            "description_similarity": round(self.description_similarity, 4),
            "parameter_similarity": round(self.parameter_similarity, 4),
        }


def _split_identifier(text: str) -> list[str]:
    spaced = _CAMEL_RE.sub(r"\1 \2", text).replace("_", " ").replace("-", " ").lower()
    raw_tokens = _TOKEN_RE.findall(spaced)
    return [_simple_stem(tok) for tok in raw_tokens if tok not in _STOPWORDS]


def _simple_stem(word: str) -> str:
    w = _VERB_CANONICAL.get(word, word)
    for suffix in ("ing", "ed", "es", "s"):
        if len(w) > len(suffix) + 2 and w.endswith(suffix):
            w = w[: -len(suffix)]
            break
    return _VERB_CANONICAL.get(w, w)


def jaro_winkler(s1: str, s2: str, prefix_weight: float = 0.1) -> float:
    """Compute exact Jaro-Winkler string similarity in [0.0, 1.0]."""
    if s1 == s2:
        return 1.0
    len1, len2 = len(s1), len(s2)
    if len1 == 0 or len2 == 0:
        return 0.0

    match_dist = max(0, max(len1, len2) // 2 - 1)
    s1_matches = [False] * len1
    s2_matches = [False] * len2
    matches = 0

    for i in range(len1):
        start = max(0, i - match_dist)
        end = min(i + match_dist + 1, len2)
        for j in range(start, end):
            if s2_matches[j] or s1[i] != s2[j]:
                continue
            s1_matches[i] = True
            s2_matches[j] = True
            matches += 1
            break

    if matches == 0:
        return 0.0

    transpositions = 0
    k = 0
    for i in range(len1):
        if not s1_matches[i]:
            continue
        while not s2_matches[k]:
            k += 1
        if s1[i] != s2[k]:
            transpositions += 1
        k += 1

    jaro = (matches / len1 + matches / len2 + (matches - transpositions / 2.0) / matches) / 3.0
    prefix = 0
    for c1, c2 in zip(s1[:4], s2[:4], strict=False):
        if c1 == c2:
            prefix += 1
        else:
            break
    return min(1.0, jaro + prefix * prefix_weight * (1.0 - jaro))


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 0.0
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def _doc_terms(text: str) -> list[str]:
    tokens = _split_identifier(text)
    bigrams = [f"{tokens[i]}_{tokens[i + 1]}" for i in range(len(tokens) - 1)]
    return tokens + bigrams


def _build_tfidf_vectors(docs: Sequence[list[str]]) -> list[dict[str, float]]:
    n_docs = len(docs)
    if n_docs == 0:
        return []
    df: Counter[str] = Counter()
    for terms in docs:
        df.update(set(terms))

    vectors: list[dict[str, float]] = []
    for terms in docs:
        if not terms:
            vectors.append({})
            continue
        tf = Counter(terms)
        vec: dict[str, float] = {}
        norm_sq = 0.0
        for term, count in tf.items():
            idf = math.log((n_docs + 1.0) / (df[term] + 1.0)) + 1.0
            weight = (1.0 + math.log(count)) * idf
            vec[term] = weight
            norm_sq += weight * weight
        norm = math.sqrt(norm_sq)
        if norm > 0.0:
            vec = {k: v / norm for k, v in vec.items()}
        vectors.append(vec)
    return vectors


def _cosine(v1: dict[str, float], v2: dict[str, float]) -> float:
    if not v1 or not v2:
        return 0.0
    if len(v1) > len(v2):
        v1, v2 = v2, v1
    return sum(val * v2.get(term, 0.0) for term, val in v1.items())


def _extract_param_keys(tool: McpToolDefinition) -> set[str]:
    props = tool.input_schema.get("properties")
    if isinstance(props, dict):
        return {k.lower() for k in props}
    return set()


def find_ambiguous_tool_pairs(
    tools: Sequence[McpToolDefinition],
    *,
    threshold: float = 0.65,
) -> list[AmbiguousToolPair]:
    """Identify pairs of tools whose composite similarity meets or exceeds `threshold`.

    Composite score:
        0.45 * name_sim + 0.40 * desc_sim + 0.15 * param_sim
    where `name_sim` blends Jaro-Winkler and canonicalized token Jaccard.
    """
    n = len(tools)
    if n < 2:
        return []

    name_tokens = [set(_split_identifier(t.name)) for t in tools]
    norm_names = ["_".join(_split_identifier(t.name)) for t in tools]
    desc_docs = [_doc_terms(t.description or "") for t in tools]
    desc_vecs = _build_tfidf_vectors(desc_docs)
    param_sets = [_extract_param_keys(t) for t in tools]

    pairs: list[AmbiguousToolPair] = []
    for i in range(n):
        for j in range(i + 1, n):
            jw = jaro_winkler(norm_names[i], norm_names[j])
            tok_jac = _jaccard(name_tokens[i], name_tokens[j])
            name_sim = 0.5 * jw + 0.5 * tok_jac

            # Fast lower-bound prune: even if desc=1.0 and param=1.0, max score is 0.45*name + 0.55
            if 0.45 * name_sim + 0.55 < threshold:
                continue

            desc_sim = _cosine(desc_vecs[i], desc_vecs[j])
            param_sim = _jaccard(param_sets[i], param_sets[j])
            composite = 0.45 * name_sim + 0.40 * desc_sim + 0.15 * param_sim
            if composite >= threshold:
                pairs.append(
                    AmbiguousToolPair(
                        tool_a=tools[i].name,
                        tool_b=tools[j].name,
                        score=composite,
                        name_similarity=name_sim,
                        description_similarity=desc_sim,
                        parameter_similarity=param_sim,
                    )
                )

    pairs.sort(key=lambda p: (-p.score, p.tool_a, p.tool_b))
    return pairs
