"""Unit tests for M2 VCR: cassette I/O, fail-closed redaction, matcher, and ReplayTransport."""

from __future__ import annotations

from pathlib import Path

import pytest

from pytest_mcp.errors import CassetteError, RedactionError, UnrecordedMCPCallError
from pytest_mcp.protocol.jsonrpc import (
    JsonObject,
    JsonRpcRequest,
    JsonRpcSuccessResponse,
)
from pytest_mcp.vcr.cassette import (
    CASSETTE_SCHEMA_VERSION,
    Cassette,
    CassetteInteraction,
    CassetteMetadata,
    load_cassette,
    save_cassette_atomic,
)
from pytest_mcp.vcr.matcher import MatcherConfig, RequestMatcher
from pytest_mcp.vcr.redactor import CassetteRedactor, RedactionConfig, redact_json_object
from pytest_mcp.vcr.replay import ReplayTransport


def _sample_cassette() -> Cassette:
    return Cassette(
        schema_version=CASSETTE_SCHEMA_VERSION,
        metadata=CassetteMetadata(server_name="demo-server", transport="stdio"),
        interactions=(
            CassetteInteraction(
                seq=0,
                method="tools/call",
                params={"name": "get_ticket", "arguments": {"ticket_id": "TKT-1"}},
                response={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {"content": [{"type": "text", "text": "open"}], "isError": False},
                },
                latency_ms=4.2,
            ),
            CassetteInteraction(
                seq=1,
                method="tools/call",
                params={"name": "get_ticket", "arguments": {"ticket_id": "TKT-1"}},
                response={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "result": {"content": [{"type": "text", "text": "closed"}], "isError": False},
                },
                latency_ms=3.1,
            ),
        ),
    )


def test_cassette_atomic_save_load_and_version_guard(tmp_path: Path) -> None:
    cass = _sample_cassette()
    path = tmp_path / "nested" / "demo.mcp-cassette.json"
    save_cassette_atomic(cass, path)
    loaded = load_cassette(path)
    assert loaded == cass
    # Canonical sorted-key formatting ensures clean git diffs
    text = path.read_text(encoding="utf-8")
    assert text.endswith("\n")
    assert '"schema_version": "1.0"' in text

    bad_path = tmp_path / "bad.json"
    bad_path.write_text('{"schema_version": "9.9", "metadata": {}, "interactions": []}')
    with pytest.raises(CassetteError, match="Unsupported cassette schema_version"):
        load_cassette(bad_path)


def test_redactor_scrubs_all_default_patterns_env_vars_and_nested_json() -> None:
    env_secret = "super_secret_env_value_987654321"
    redactor = CassetteRedactor(
        RedactionConfig(
            scrub_env_secrets=True,
            env_source={"MY_SERVICE_API_KEY": env_secret, "SAFE_VAR": "public_info"},
        )
    )
    payload: JsonObject = {
        "authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3OCJ9.sig123456789",
        "nested_text": (
            '{"api_key": "sk-proj-abcdefghijklmnop1234567890", '
            f'"env": "{env_secret}", '
            '"gh": "ghp_1234567890abcdefghij1234567890", '
            '"aws": "AKIAIOSFODNN7EXAMPLE", '
            '"slack": "xoxb-1234567890-abcdef123456", '
            '"ok": "visible"}'
        ),
    }
    scrubbed = redact_json_object(payload, redactor=redactor)
    dumped = str(scrubbed)
    for leaked in (
        "eyJhbGciOiJIUzI1NiJ9",
        "sk-proj-abcdefghijklmnop1234567890",
        env_secret,
        "ghp_1234567890abcdefghij1234567890",
        "AKIAIOSFODNN7EXAMPLE",
        "xoxb-1234567890-abcdef123456",
    ):
        assert leaked not in dumped
    assert "visible" in dumped
    assert "<REDACTED:" in dumped


def test_redactor_invalid_regex_and_assert_clean_fail_closed() -> None:
    with pytest.raises(RedactionError):
        CassetteRedactor(RedactionConfig(extra_patterns=(("BAD", "[unclosed"),)))

    redactor = CassetteRedactor(RedactionConfig(extra_literal_secrets=("my-top-secret-token",)))
    with pytest.raises(RedactionError, match="literal secret remained"):
        redactor.assert_clean("oops my-top-secret-token leaked")


def test_request_matcher_modes_and_closest_diff() -> None:
    cass = _sample_cassette()
    matcher = RequestMatcher(cass.interactions, config=MatcherConfig(mode="exact"))

    # Sequential replay returns seq=0 then seq=1 for identical calls
    r1 = JsonRpcRequest(
        id=99,
        method="tools/call",
        params={"name": "get_ticket", "arguments": {"ticket_id": "TKT-1"}},
    )
    m1 = matcher.match(r1)
    assert m1 is not None
    assert m1.seq == 0
    m2 = matcher.match(r1)
    assert m2 is not None
    assert m2.seq == 1
    assert matcher.match(r1) is None

    # Ignore fields & subset matching
    sub_matcher = RequestMatcher(
        cass.interactions,
        config=MatcherConfig(mode="ignore_fields", ignore_fields=frozenset({"trace_id"})),
    )
    r_with_trace = JsonRpcRequest(
        id=1,
        method="tools/call",
        params={"name": "get_ticket", "arguments": {"ticket_id": "TKT-1"}, "trace_id": "xyz"},
    )
    assert sub_matcher.match(r_with_trace) is not None

    mismatch = matcher.format_closest_mismatch(
        JsonRpcRequest(
            id=5,
            method="tools/call",
            params={"name": "get_ticket", "arguments": {"ticket_id": "TKT-999"}},
        )
    )
    assert "TKT-999" in mismatch
    assert "TKT-1" in mismatch


async def test_replay_transport_rebinds_ids_and_fails_closed() -> None:
    transport = ReplayTransport(_sample_cassette())
    await transport.start()
    resp = await transport.send_request(
        JsonRpcRequest(
            id="client-req-77",
            method="tools/call",
            params={"name": "get_ticket", "arguments": {"ticket_id": "TKT-1"}},
        )
    )
    assert isinstance(resp, JsonRpcSuccessResponse)
    assert resp.id == "client-req-77"

    with pytest.raises(UnrecordedMCPCallError, match="Unrecorded MCP call"):
        await transport.send_request(
            JsonRpcRequest(
                id="client-req-78",
                method="tools/call",
                params={"name": "unknown_tool", "arguments": {}},
            )
        )
    await transport.close()
