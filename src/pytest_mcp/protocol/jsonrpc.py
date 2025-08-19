"""Strict JSON-RPC 2.0 wire types, canonical JSON serialization, and frame parsing."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal, TypeAlias

from pytest_mcp.errors import ProtocolError

JsonPrimitive: TypeAlias = bool | int | float | str | None
JsonValue: TypeAlias = JsonPrimitive | list["JsonValue"] | dict[str, "JsonValue"]
JsonObject: TypeAlias = dict[str, JsonValue]
RequestId: TypeAlias = int | str

JSONRPC_VERSION: Literal["2.0"] = "2.0"

# Standard JSON-RPC 2.0 error codes
PARSE_ERROR: int = -32700
INVALID_REQUEST: int = -32600
METHOD_NOT_FOUND: int = -32601
INVALID_PARAMS: int = -32602
INTERNAL_ERROR: int = -32603


def is_json_object(value: object) -> bool:
    """Return True if value is a dict with string keys."""
    return isinstance(value, dict) and all(isinstance(k, str) for k in value)


def ensure_json_value(value: object) -> JsonValue:
    """Validate and narrow an arbitrary decoded Python value into JsonValue."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, list):
        return [ensure_json_value(item) for item in value]
    if isinstance(value, dict):
        result: JsonObject = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ProtocolError(f"JSON object key must be str, got {type(key).__name__}")
            result[key] = ensure_json_value(item)
        return result
    raise ProtocolError(f"Unsupported non-JSON value type: {type(value).__name__}")


def ensure_json_object(value: object, *, field: str = "object") -> JsonObject:
    """Validate and narrow a value into a JSON object (dict[str, JsonValue])."""
    narrowed = ensure_json_value(value)
    if not isinstance(narrowed, dict):
        raise ProtocolError(f"Expected JSON object for {field}, got {type(narrowed).__name__}")
    return narrowed


def canonical_json_dumps(value: JsonValue) -> str:
    """Serialize JsonValue deterministically with sorted keys and compact separators."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _validate_request_id(raw_id: object, *, allow_none: bool) -> RequestId | None:
    if raw_id is None:
        if allow_none:
            return None
        raise ProtocolError("JSON-RPC request 'id' must be int or str, not null")
    if isinstance(raw_id, bool) or not isinstance(raw_id, int | str):
        raise ProtocolError(f"JSON-RPC 'id' must be int or str, got {type(raw_id).__name__}")
    return raw_id


@dataclass(frozen=True, slots=True)
class JsonRpcRequest:
    """JSON-RPC 2.0 request expecting a matching response."""

    id: RequestId
    method: str
    params: JsonObject | None = None
    jsonrpc: Literal["2.0"] = JSONRPC_VERSION

    def __post_init__(self) -> None:
        if self.jsonrpc != "2.0":
            raise ProtocolError(f"Invalid jsonrpc version: {self.jsonrpc!r}")
        _validate_request_id(self.id, allow_none=False)
        if not isinstance(self.method, str) or not self.method:
            raise ProtocolError("JSON-RPC request 'method' must be a non-empty string")
        if self.params is not None and not is_json_object(self.params):
            raise ProtocolError("JSON-RPC request 'params' must be a JSON object when present")

    def to_dict(self) -> JsonObject:
        out: JsonObject = {"jsonrpc": self.jsonrpc, "id": self.id, "method": self.method}
        if self.params is not None:
            out["params"] = self.params
        return out


@dataclass(frozen=True, slots=True)
class JsonRpcNotification:
    """JSON-RPC 2.0 notification (strictly omits 'id')."""

    method: str
    params: JsonObject | None = None
    jsonrpc: Literal["2.0"] = JSONRPC_VERSION

    def __post_init__(self) -> None:
        if self.jsonrpc != "2.0":
            raise ProtocolError(f"Invalid jsonrpc version: {self.jsonrpc!r}")
        if not isinstance(self.method, str) or not self.method:
            raise ProtocolError("JSON-RPC notification 'method' must be a non-empty string")
        if self.params is not None and not is_json_object(self.params):
            raise ProtocolError("JSON-RPC notification 'params' must be a JSON object when present")

    def to_dict(self) -> JsonObject:
        out: JsonObject = {"jsonrpc": self.jsonrpc, "method": self.method}
        if self.params is not None:
            out["params"] = self.params
        return out


@dataclass(frozen=True, slots=True)
class JsonRpcErrorObject:
    """JSON-RPC 2.0 error payload."""

    code: int
    message: str
    data: JsonValue | None = None

    def __post_init__(self) -> None:
        if isinstance(self.code, bool) or not isinstance(self.code, int):
            raise ProtocolError("JSON-RPC error 'code' must be an integer")
        if not isinstance(self.message, str):
            raise ProtocolError("JSON-RPC error 'message' must be a string")

    def to_dict(self) -> JsonObject:
        out: JsonObject = {"code": self.code, "message": self.message}
        if self.data is not None:
            out["data"] = self.data
        return out


@dataclass(frozen=True, slots=True)
class JsonRpcSuccessResponse:
    """JSON-RPC 2.0 success response containing 'result' (never 'error')."""

    id: RequestId | None
    result: JsonValue
    jsonrpc: Literal["2.0"] = JSONRPC_VERSION

    def __post_init__(self) -> None:
        if self.jsonrpc != "2.0":
            raise ProtocolError(f"Invalid jsonrpc version: {self.jsonrpc!r}")
        _validate_request_id(self.id, allow_none=True)

    def to_dict(self) -> JsonObject:
        return {"jsonrpc": self.jsonrpc, "id": self.id, "result": self.result}


@dataclass(frozen=True, slots=True)
class JsonRpcErrorResponse:
    """JSON-RPC 2.0 error response containing 'error' (never 'result')."""

    id: RequestId | None
    error: JsonRpcErrorObject
    jsonrpc: Literal["2.0"] = JSONRPC_VERSION

    def __post_init__(self) -> None:
        if self.jsonrpc != "2.0":
            raise ProtocolError(f"Invalid jsonrpc version: {self.jsonrpc!r}")
        _validate_request_id(self.id, allow_none=True)

    def to_dict(self) -> JsonObject:
        return {"jsonrpc": self.jsonrpc, "id": self.id, "error": self.error.to_dict()}


JsonRpcResponse: TypeAlias = JsonRpcSuccessResponse | JsonRpcErrorResponse
JsonRpcMessage: TypeAlias = (
    JsonRpcRequest | JsonRpcNotification | JsonRpcSuccessResponse | JsonRpcErrorResponse
)

_REQUEST_KEYS = frozenset({"jsonrpc", "id", "method", "params"})
_NOTIFICATION_KEYS = frozenset({"jsonrpc", "method", "params"})
_RESPONSE_KEYS = frozenset({"jsonrpc", "id", "result", "error"})


def parse_jsonrpc_object(payload: JsonObject) -> JsonRpcMessage:
    """Parse a decoded JSON object into a strictly typed JSON-RPC 2.0 message."""
    if payload.get("jsonrpc") != "2.0":
        raise ProtocolError(f"Missing or invalid 'jsonrpc' field: {payload.get('jsonrpc')!r}")

    has_method = "method" in payload
    has_result = "result" in payload
    has_error = "error" in payload

    if has_method:
        if has_result or has_error:
            raise ProtocolError(
                "JSON-RPC message cannot contain both 'method' and 'result'/'error'"
            )
        method = payload["method"]
        if not isinstance(method, str) or not method:
            raise ProtocolError("JSON-RPC 'method' must be a non-empty string")
        raw_params = payload.get("params")
        params: JsonObject | None = None
        if raw_params is not None:
            params = ensure_json_object(raw_params, field="params")
        if "id" in payload:
            extra = set(payload.keys()) - _REQUEST_KEYS
            if extra:
                raise ProtocolError(f"Unexpected JSON-RPC request keys: {sorted(extra)}")
            req_id = _validate_request_id(payload["id"], allow_none=False)
            assert req_id is not None
            return JsonRpcRequest(id=req_id, method=method, params=params)
        extra = set(payload.keys()) - _NOTIFICATION_KEYS
        if extra:
            raise ProtocolError(f"Unexpected JSON-RPC notification keys: {sorted(extra)}")
        return JsonRpcNotification(method=method, params=params)

    # Response frame: must have 'id' and mutually exclusive 'result' / 'error'
    if "id" not in payload:
        raise ProtocolError("JSON-RPC response must contain 'id'")
    if has_result and has_error:
        raise ProtocolError("JSON-RPC response cannot contain both 'result' and 'error'")
    if not has_result and not has_error:
        raise ProtocolError("JSON-RPC response must contain exactly one of 'result' or 'error'")

    extra = set(payload.keys()) - _RESPONSE_KEYS
    if extra:
        raise ProtocolError(f"Unexpected JSON-RPC response keys: {sorted(extra)}")

    resp_id = _validate_request_id(payload["id"], allow_none=True)
    if has_result:
        return JsonRpcSuccessResponse(id=resp_id, result=payload["result"])

    err_obj = ensure_json_object(payload["error"], field="error")
    err_extra = set(err_obj.keys()) - {"code", "message", "data"}
    if err_extra:
        raise ProtocolError(f"Unexpected JSON-RPC error keys: {sorted(err_extra)}")
    raw_code = err_obj.get("code")
    raw_message = err_obj.get("message")
    if isinstance(raw_code, bool) or not isinstance(raw_code, int):
        raise ProtocolError("JSON-RPC error 'code' must be an integer")
    if not isinstance(raw_message, str):
        raise ProtocolError("JSON-RPC error 'message' must be a string")
    return JsonRpcErrorResponse(
        id=resp_id,
        error=JsonRpcErrorObject(code=raw_code, message=raw_message, data=err_obj.get("data")),
    )


def parse_jsonrpc_message(raw: str | bytes) -> JsonRpcMessage:
    """Decode raw UTF-8 JSON text/bytes into a strict JSON-RPC 2.0 message."""
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    except UnicodeDecodeError as exc:
        raise ProtocolError(f"Invalid UTF-8 in JSON-RPC frame: {exc}") from exc
    try:
        decoded: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"Malformed JSON in JSON-RPC frame: {exc}") from exc
    obj = ensure_json_object(decoded, field="frame")
    return parse_jsonrpc_object(obj)


def serialize_jsonrpc_message(msg: JsonRpcMessage) -> str:
    """Serialize a strict JSON-RPC 2.0 message into compact single-line JSON."""
    return json.dumps(msg.to_dict(), separators=(",", ":"), ensure_ascii=False)
