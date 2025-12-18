"""Property-based tests proving lossless JSON Schema compression equivalence."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st
from jsonschema import Draft202012Validator

from pytest_mcp.lint.compressor import compress_tool_schema
from pytest_mcp.protocol.jsonrpc import JsonObject, JsonValue
from pytest_mcp.protocol.mcp_types import McpToolDefinition

_PROP_TYPES = st.sampled_from(["string", "integer", "number", "boolean"])


@st.composite
def _json_schema_strategy(draw: st.DrawFn) -> JsonObject:
    n_props = draw(st.integers(min_value=1, max_value=5))
    props: JsonObject = {}
    required: list[JsonValue] = []

    for i in range(n_props):
        name = f"field_{i}"
        ptype = draw(_PROP_TYPES)
        nullable = draw(st.booleans())
        include_title = draw(st.booleans())

        if nullable:
            prop_schema: JsonObject = {
                "anyOf": [{"type": ptype}, {"type": "null"}],
                "description": f"Nullable {ptype} field.",
            }
        else:
            prop_schema = {
                "type": ptype,
                "description": f"Required or optional {ptype} field.",
            }
        if include_title:
            prop_schema["title"] = f"Field {i}"
        props[name] = prop_schema
        if draw(st.booleans()):
            required.append(name)

    schema: JsonObject = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "GeneratedToolInput",
        "type": "object",
        "properties": props,
        "additionalProperties": draw(st.booleans()),
    }
    if required:
        schema["required"] = required
    if draw(st.booleans()):
        schema["$defs"] = {
            "DeadDef": {"type": "object", "properties": {"unused": {"type": "string"}}}
        }
    return schema


_PAYLOAD_VALUES: st.SearchStrategy[JsonValue] = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-10, max_value=10),
    st.floats(allow_nan=False, allow_infinity=False, min_value=-10.0, max_value=10.0),
    st.text(alphabet="abc123", max_size=6),
    st.lists(st.integers(min_value=0, max_value=3), max_size=2),
)


@settings(max_examples=120, deadline=None)
@given(
    schema=_json_schema_strategy(),
    payloads=st.lists(
        st.dictionaries(
            keys=st.sampled_from(["field_0", "field_1", "field_2", "field_3", "extra"]),
            values=_PAYLOAD_VALUES,
            max_size=5,
        ),
        min_size=5,
        max_size=12,
    ),
)
def test_compressor_preserves_json_schema_validation_equivalence(
    schema: JsonObject,
    payloads: list[JsonObject],
) -> None:
    tool = McpToolDefinition(name="prop_tool", description="Test tool.", input_schema=schema)
    compressed_tool, _stats = compress_tool_schema(tool)

    v_orig = Draft202012Validator(schema)
    v_comp = Draft202012Validator(compressed_tool.input_schema)

    for payload in payloads:
        assert v_orig.is_valid(payload) == v_comp.is_valid(payload)
