"""Hypothesis property tests verifying fail-closed VCR secret redaction invariants."""

from __future__ import annotations

import json

from hypothesis import given, settings
from hypothesis import strategies as st

from pytest_mcp.protocol.jsonrpc import JsonObject
from pytest_mcp.vcr.redactor import CassetteRedactor, RedactionConfig, redact_json_object

_ALNUM = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


@st.composite
def _synthetic_secret(draw: st.DrawFn) -> str:
    kind = draw(st.sampled_from(["openai", "github", "slack", "aws", "bearer", "jwt"]))
    if kind == "openai":
        return "sk-proj-" + draw(st.text(alphabet=_ALNUM, min_size=24, max_size=32))
    if kind == "github":
        return "ghp_" + draw(st.text(alphabet=_ALNUM, min_size=24, max_size=36))
    if kind == "slack":
        return "xoxb-" + draw(st.text(alphabet=_ALNUM + "-", min_size=14, max_size=24))
    if kind == "aws":
        return "AKIA" + draw(
            st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", min_size=16, max_size=16)
        )
    if kind == "bearer":
        return "Bearer " + draw(st.text(alphabet=_ALNUM, min_size=18, max_size=30))
    part1 = "eyJ" + draw(st.text(alphabet=_ALNUM, min_size=10, max_size=16))
    part2 = "eyJ" + draw(st.text(alphabet=_ALNUM, min_size=10, max_size=16))
    part3 = draw(st.text(alphabet=_ALNUM, min_size=10, max_size=16))
    return f"{part1}.{part2}.{part3}"


@settings(max_examples=120, deadline=None)
@given(
    secret=_synthetic_secret(),
    prefix=st.text(alphabet="abcdef012345 ", max_size=12),
    suffix=st.text(alphabet="abcdef012345 ", max_size=12),
)
def test_redactor_never_leaks_synthetic_secrets(
    secret: str,
    prefix: str,
    suffix: str,
) -> None:
    redactor = CassetteRedactor(RedactionConfig(scrub_env_secrets=False))
    payload: JsonObject = {
        "plain": f"{prefix} {secret} {suffix}",
        "nested": {"list": [{"text": json.dumps({"inner": secret, "ok": 1})}]},
        "api_key": secret,
    }
    scrubbed = redact_json_object(payload, redactor=redactor)
    serialized = json.dumps(scrubbed, sort_keys=True)
    assert secret not in serialized
    assert "<REDACTED:" in serialized
