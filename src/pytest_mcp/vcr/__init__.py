"""Deterministic MCP trajectory VCR: cassette, fail-closed redactor, matcher, proxy, replay."""

from __future__ import annotations

from pytest_mcp.vcr.cassette import (
    CASSETTE_SCHEMA_VERSION,
    Cassette,
    CassetteInteraction,
    CassetteMetadata,
    TransportKind,
    load_cassette,
    save_cassette_atomic,
)
from pytest_mcp.vcr.matcher import MatcherConfig, MatchMode, RequestMatcher
from pytest_mcp.vcr.proxy import LoopbackHttpVcrProxy
from pytest_mcp.vcr.redactor import (
    CassetteRedactor,
    RedactionConfig,
    build_default_redactor,
    collect_redacted_placeholders,
    redact_json_object,
)
from pytest_mcp.vcr.replay import RecordMode, ReplayTransport, VcrTransport

__all__ = [
    "CASSETTE_SCHEMA_VERSION",
    "Cassette",
    "CassetteInteraction",
    "CassetteMetadata",
    "CassetteRedactor",
    "LoopbackHttpVcrProxy",
    "MatchMode",
    "MatcherConfig",
    "RecordMode",
    "RedactionConfig",
    "ReplayTransport",
    "RequestMatcher",
    "TransportKind",
    "VcrTransport",
    "build_default_redactor",
    "collect_redacted_placeholders",
    "load_cassette",
    "redact_json_object",
    "save_cassette_atomic",
]
