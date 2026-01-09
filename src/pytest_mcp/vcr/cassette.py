"""Deterministic `.mcp-cassette.json` v1.0 schema and atomic persistence."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pytest_mcp.errors import CassetteError
from pytest_mcp.protocol.jsonrpc import (
    JsonObject,
    JsonValue,
    ensure_json_object,
    ensure_json_value,
)
from pytest_mcp.protocol.mcp_types import DEFAULT_PROTOCOL_VERSION

CASSETTE_SCHEMA_VERSION = "1.0"
TransportKind = Literal["stdio", "http", "replay"]


@dataclass(frozen=True, slots=True)
class CassetteMetadata:
    """Header metadata stored in a `.mcp-cassette.json` file."""

    server_name: str
    transport: TransportKind = "stdio"
    protocol_version: str = DEFAULT_PROTOCOL_VERSION
    recorded_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    schema_hash: str | None = None

    def to_dict(self) -> JsonObject:
        out: JsonObject = {
            "server_name": self.server_name,
            "transport": self.transport,
            "protocol_version": self.protocol_version,
            "recorded_at": self.recorded_at,
        }
        if self.schema_hash is not None:
            out["schema_hash"] = self.schema_hash
        return out

    @classmethod
    def from_json(cls, raw: JsonValue) -> CassetteMetadata:
        obj = ensure_json_object(raw, field="cassette.metadata")
        server_name = obj.get("server_name")
        if not isinstance(server_name, str) or not server_name:
            raise CassetteError("Cassette metadata missing string 'server_name'")
        raw_transport = obj.get("transport", "stdio")
        transport: TransportKind
        if raw_transport == "http":
            transport = "http"
        elif raw_transport == "replay":
            transport = "replay"
        else:
            transport = "stdio"
        proto = obj.get("protocol_version")
        protocol_version = proto if isinstance(proto, str) and proto else DEFAULT_PROTOCOL_VERSION
        recorded = obj.get("recorded_at")
        recorded_at = recorded if isinstance(recorded, str) else ""
        raw_hash = obj.get("schema_hash")
        schema_hash = raw_hash if isinstance(raw_hash, str) else None
        return cls(
            server_name=server_name,
            transport=transport,
            protocol_version=protocol_version,
            recorded_at=recorded_at,
            schema_hash=schema_hash,
        )


@dataclass(frozen=True, slots=True)
class CassetteInteraction:
    """Single redacted JSON-RPC request/response interaction recorded in order."""

    seq: int
    method: str
    params: JsonObject | None
    response: JsonObject
    latency_ms: float = 0.0
    http_status: int | None = None

    def to_dict(self) -> JsonObject:
        out: JsonObject = {
            "seq": self.seq,
            "method": self.method,
            "params": self.params,
            "response": self.response,
            "latency_ms": round(self.latency_ms, 3),
        }
        if self.http_status is not None:
            out["http_status"] = self.http_status
        return out

    @classmethod
    def from_json(cls, raw: JsonValue, *, index: int) -> CassetteInteraction:
        obj = ensure_json_object(raw, field=f"interactions[{index}]")
        seq = obj.get("seq", index)
        if not isinstance(seq, int) or isinstance(seq, bool):
            raise CassetteError(f"Interaction {index} has non-integer 'seq'")
        method = obj.get("method")
        if not isinstance(method, str) or not method:
            raise CassetteError(f"Interaction {index} missing string 'method'")
        raw_params = obj.get("params")
        params = (
            ensure_json_object(raw_params, field=f"interactions[{index}].params")
            if raw_params is not None
            else None
        )
        response = ensure_json_object(obj.get("response"), field=f"interactions[{index}].response")
        raw_lat = obj.get("latency_ms", 0.0)
        latency_ms = float(raw_lat) if isinstance(raw_lat, int | float) else 0.0
        raw_status = obj.get("http_status")
        http_status = (
            raw_status if isinstance(raw_status, int) and not isinstance(raw_status, bool) else None
        )
        return cls(
            seq=seq,
            method=method,
            params=params,
            response=response,
            latency_ms=latency_ms,
            http_status=http_status,
        )


@dataclass(frozen=True, slots=True)
class Cassette:
    """Immutable deterministic MCP interaction cassette (`.mcp-cassette.json`)."""

    schema_version: str
    metadata: CassetteMetadata
    interactions: tuple[CassetteInteraction, ...]

    def to_dict(self) -> JsonObject:
        return {
            "schema_version": self.schema_version,
            "metadata": self.metadata.to_dict(),
            "interactions": [item.to_dict() for item in self.interactions],
        }

    def to_canonical_json(self) -> str:
        """Render clean, git-diffable sorted-key JSON with trailing newline."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"

    @classmethod
    def from_json(cls, raw: JsonValue) -> Cassette:
        obj = ensure_json_object(raw, field="cassette")
        version = obj.get("schema_version")
        if version != CASSETTE_SCHEMA_VERSION:
            raise CassetteError(
                f"Unsupported cassette schema_version {version!r} "
                f"(expected {CASSETTE_SCHEMA_VERSION!r})"
            )
        metadata = CassetteMetadata.from_json(obj.get("metadata"))
        raw_interactions = obj.get("interactions")
        if not isinstance(raw_interactions, list):
            raise CassetteError("Cassette missing list 'interactions'")
        interactions = tuple(
            CassetteInteraction.from_json(item, index=i) for i, item in enumerate(raw_interactions)
        )
        return cls(schema_version=version, metadata=metadata, interactions=interactions)


def load_cassette(path: Path | str) -> Cassette:
    """Load and strictly validate a `.mcp-cassette.json` file."""
    file_path = Path(path)
    try:
        raw_text = file_path.read_text(encoding="utf-8")
        decoded: object = json.loads(raw_text)
    except (OSError, json.JSONDecodeError) as exc:
        raise CassetteError(f"Failed to load cassette {file_path}: {exc}") from exc
    return Cassette.from_json(ensure_json_value(decoded))


def save_cassette_atomic(cassette: Cassette, path: Path | str) -> Path:
    """Atomically write a cassette to disk using temp file + `os.replace`."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = cassette.to_canonical_json().encode("utf-8")

    fd, tmp_name = tempfile.mkstemp(prefix=".mcp-cassette-", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception as exc:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise CassetteError(f"Failed to atomically save cassette {target}: {exc}") from exc
    return target
