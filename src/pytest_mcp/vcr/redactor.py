"""Fail-closed recursive secret redaction for MCP VCR cassettes."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from pytest_mcp.errors import RedactionError
from pytest_mcp.protocol.jsonrpc import JsonObject, JsonValue

# Default ordered secret patterns (kind, compiled regex)
DEFAULT_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("BEARER", re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{12,}", re.IGNORECASE)),
    ("BASIC_AUTH", re.compile(r"Basic\s+[A-Za-z0-9+/=]{12,}", re.IGNORECASE)),
    ("OPENAI_KEY", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}\b")),
    ("GITHUB_TOKEN", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("GITHUB_PAT", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("SLACK_TOKEN", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("AWS_KEY", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (
        "JWT",
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    ),
    (
        "PRIVATE_KEY",
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z ]*PRIVATE KEY-----"),
    ),
)

SENSITIVE_KEY_NAMES: frozenset[str] = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "api_key",
        "apikey",
        "api-key",
        "access_token",
        "refresh_token",
        "id_token",
        "client_secret",
        "password",
        "passwd",
        "secret",
        "secret_key",
        "private_key",
        "cookie",
        "set-cookie",
        "session_token",
        "token",
    }
)

SENSITIVE_ENV_SUFFIXES: tuple[str, ...] = (
    "_KEY",
    "_TOKEN",
    "_SECRET",
    "_PASSWORD",
    "_PASSWD",
    "_CREDENTIAL",
    "_CREDENTIALS",
    "_APIKEY",
)
SENSITIVE_ENV_EXACT: frozenset[str] = frozenset(
    {"DATABASE_URL", "REDIS_URL", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GITHUB_TOKEN"}
)


def _deterministic_token(kind: str, raw: str) -> str:
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    return f"<REDACTED:{kind}:{digest}>"


@dataclass(frozen=True, slots=True)
class RedactionConfig:
    """Configuration for fail-closed cassette redaction."""

    extra_patterns: tuple[tuple[str, str], ...] = ()
    extra_literal_secrets: tuple[str, ...] = ()
    extra_sensitive_keys: frozenset[str] = frozenset()
    scrub_env_secrets: bool = True
    env_source: Mapping[str, str] | None = None


class CassetteRedactor:
    """Fail-closed recursive secret scrubber guaranteeing zero plaintext leakage."""

    def __init__(self, config: RedactionConfig | None = None) -> None:
        cfg = config or RedactionConfig()
        compiled: list[tuple[str, re.Pattern[str]]] = list(DEFAULT_SECRET_PATTERNS)
        for kind, pattern_str in cfg.extra_patterns:
            try:
                compiled.append((kind.upper(), re.compile(pattern_str)))
            except re.error as exc:
                raise RedactionError(f"Invalid custom redaction regex for {kind!r}: {exc}") from exc
        self._patterns: tuple[tuple[str, re.Pattern[str]], ...] = tuple(compiled)
        self._sensitive_keys: frozenset[str] = SENSITIVE_KEY_NAMES | {
            k.lower() for k in cfg.extra_sensitive_keys
        }

        literals: set[str] = {s for s in cfg.extra_literal_secrets if len(s) >= 6}
        if cfg.scrub_env_secrets:
            env_map = cfg.env_source if cfg.env_source is not None else os.environ
            for env_k, env_v in env_map.items():
                if len(env_v) < 8:
                    continue
                upper = env_k.upper()
                if upper in SENSITIVE_ENV_EXACT or upper.endswith(SENSITIVE_ENV_SUFFIXES):
                    literals.add(env_v)
        # Longest literals first so substrings cannot break longer token scrubbing
        self._literals: tuple[str, ...] = tuple(sorted(literals, key=len, reverse=True))

    def redact_string(self, text: str) -> str:
        """Scrub all secret patterns and registered literal secrets from a string."""
        if not text:
            return text

        # If string looks like embedded JSON (common in MCP content[].text), recursively scrub
        # structured fields too so sensitive keys inside nested JSON get caught.
        stripped = text.strip()
        if (stripped.startswith("{") and stripped.endswith("}")) or (
            stripped.startswith("[") and stripped.endswith("]")
        ):
            try:
                parsed: object = json.loads(text)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict | list):
                scrubbed_nested = self.redact_value(parsed)
                return json.dumps(scrubbed_nested, sort_keys=True, ensure_ascii=False)

        result = text
        for literal in self._literals:
            if literal in result:
                result = result.replace(literal, _deterministic_token("SECRET", literal))

        for kind, regex in self._patterns:

            def _repl(match: re.Match[str], k: str = kind) -> str:
                return _deterministic_token(k, match.group(0))

            result = regex.sub(_repl, result)
        return result

    def redact_value(self, value: JsonValue) -> JsonValue:
        """Recursively scrub a JSON value tree."""
        if isinstance(value, str):
            return self.redact_string(value)
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]
        if isinstance(value, dict):
            out: JsonObject = {}
            for k, v in value.items():
                if k.lower() in self._sensitive_keys:
                    if isinstance(v, str) and v:
                        out[k] = _deterministic_token("KEY_VALUE", v)
                    elif v is not None:
                        out[k] = _deterministic_token("KEY_VALUE", json.dumps(v, sort_keys=True))
                    else:
                        out[k] = None
                else:
                    out[k] = self.redact_value(v)
            return out
        return value

    def redact_headers(self, headers: Mapping[str, str]) -> dict[str, str]:
        """Scrub HTTP headers fail-closed."""
        out: dict[str, str] = {}
        for k, v in headers.items():
            if k.lower() in self._sensitive_keys:
                out[k] = _deterministic_token("HEADER", v)
            else:
                out[k] = self.redact_string(v)
        return out

    def assert_clean(self, serialized_text: str) -> None:
        """Fail-closed post-redaction check guaranteeing zero leaks before writing disk."""
        for literal in self._literals:
            if literal in serialized_text:
                raise RedactionError(
                    "Fail-closed redaction verification failed: literal secret remained in output"
                )
        for kind, regex in self._patterns:
            if regex.search(serialized_text) is not None:
                raise RedactionError(
                    f"Fail-closed redaction verification failed: pattern {kind} remained in output"
                )


def redact_json_object(
    obj: JsonObject,
    *,
    redactor: CassetteRedactor | None = None,
    extra_secrets: Sequence[str] = (),
) -> JsonObject:
    """Convenience helper to redact and fail-closed verify a JSON object."""
    active = redactor or CassetteRedactor(
        RedactionConfig(extra_literal_secrets=tuple(extra_secrets))
    )
    scrubbed = active.redact_value(obj)
    if not isinstance(scrubbed, dict):
        raise RedactionError("Redacted root object is not a JSON object")
    active.assert_clean(json.dumps(scrubbed, sort_keys=True, ensure_ascii=False))
    return scrubbed


def collect_redacted_placeholders(value: JsonValue) -> set[str]:
    """Return all `<REDACTED:...>` placeholders present in a JSON tree."""
    found: set[str] = set()
    _walk_placeholders(value, found)
    return found


def _walk_placeholders(value: JsonValue, out: set[str]) -> None:
    if isinstance(value, str):
        for match in re.findall(r"<REDACTED:[A-Z0-9_]+:[0-9a-f]{8}>", value):
            out.add(match)
    elif isinstance(value, list):
        for item in value:
            _walk_placeholders(item, out)
    elif isinstance(value, dict):
        for v in value.values():
            _walk_placeholders(v, out)


def build_default_redactor(
    *,
    extra_secrets: Iterable[str] = (),
    extra_patterns: Iterable[tuple[str, str]] = (),
    scrub_env_secrets: bool = True,
) -> CassetteRedactor:
    """Factory for standard CassetteRedactor instances."""
    return CassetteRedactor(
        RedactionConfig(
            extra_patterns=tuple(extra_patterns),
            extra_literal_secrets=tuple(extra_secrets),
            scrub_env_secrets=scrub_env_secrets,
        )
    )
