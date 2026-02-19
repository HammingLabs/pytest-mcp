"""Pure offline replay engine and VCR record/replay controller."""

from __future__ import annotations

import copy
import json
import time
from pathlib import Path
from typing import Literal

from pytest_mcp.errors import CassetteError, UnrecordedMCPCallError
from pytest_mcp.protocol.jsonrpc import (
    JsonObject,
    JsonRpcNotification,
    JsonRpcRequest,
    JsonRpcResponse,
    parse_jsonrpc_message,
)
from pytest_mcp.protocol.mcp_types import McpTransport
from pytest_mcp.vcr.cassette import (
    CASSETTE_SCHEMA_VERSION,
    Cassette,
    CassetteInteraction,
    CassetteMetadata,
    TransportKind,
    load_cassette,
    save_cassette_atomic,
)
from pytest_mcp.vcr.matcher import MatcherConfig, RequestMatcher
from pytest_mcp.vcr.redactor import CassetteRedactor, redact_json_object

RecordMode = Literal["none", "once", "new_episodes", "all"]


def _rebind_response_id(raw_response: JsonObject, request_id: int | str) -> JsonRpcResponse:
    """Return a parsed JsonRpcResponse with the live request's JSON-RPC `id` rebound."""
    patched = copy.deepcopy(raw_response)
    patched["id"] = request_id
    parsed = parse_jsonrpc_message(json.dumps(patched))
    if isinstance(parsed, JsonRpcRequest | JsonRpcNotification):
        raise CassetteError("Recorded cassette response is not a JSON-RPC response frame")
    return parsed


class ReplayTransport:
    """Zero-socket, zero-subprocess offline MCP replay transport backed by a Cassette."""

    def __init__(
        self,
        cassette: Cassette,
        *,
        matcher_config: MatcherConfig | None = None,
        redactor: CassetteRedactor | None = None,
    ) -> None:
        self._cassette = cassette
        self._matcher = RequestMatcher(cassette.interactions, config=matcher_config)
        self._redactor = redactor or CassetteRedactor()
        self._started = False

    @property
    def cassette(self) -> Cassette:
        return self._cassette

    async def start(self) -> None:
        self._started = True

    async def send_request(
        self, request: JsonRpcRequest, *, timeout_s: float = 30.0
    ) -> JsonRpcResponse:
        _ = timeout_s
        # Scrub incoming params with the same deterministic redactor so redacted secrets match
        scrubbed_params = (
            redact_json_object(request.params, redactor=self._redactor)
            if request.params is not None
            else None
        )
        scrubbed_req = JsonRpcRequest(id=request.id, method=request.method, params=scrubbed_params)
        matched = self._matcher.match(scrubbed_req)
        if matched is None:
            raise UnrecordedMCPCallError(self._matcher.format_closest_mismatch(scrubbed_req))
        return _rebind_response_id(matched.response, request.id)

    async def send_notification(self, notification: JsonRpcNotification) -> None:
        _ = notification

    async def close(self) -> None:
        self._started = False


class VcrTransport:
    """Record/replay MCP transport supporting `none`, `once`, `new_episodes`, and `all` modes."""

    def __init__(
        self,
        cassette_path: Path | str,
        *,
        upstream: McpTransport | None = None,
        record_mode: RecordMode = "none",
        server_name: str = "mcp-server",
        transport_kind: TransportKind = "stdio",
        matcher_config: MatcherConfig | None = None,
        redactor: CassetteRedactor | None = None,
    ) -> None:
        self._path = Path(cassette_path)
        self._upstream = upstream
        self._record_mode: RecordMode = record_mode
        self._server_name = server_name
        self._transport_kind: TransportKind = transport_kind
        self._matcher_config = matcher_config or MatcherConfig()
        self._redactor = redactor or CassetteRedactor()

        self._loaded_cassette: Cassette | None = None
        self._matcher: RequestMatcher | None = None
        self._recorded: list[CassetteInteraction] = []
        self._dirty = False
        self._upstream_started = False

    @property
    def cassette_path(self) -> Path:
        return self._path

    @property
    def record_mode(self) -> RecordMode:
        return self._record_mode

    def _should_use_existing_cassette(self) -> bool:
        if self._record_mode == "all":
            return False
        return self._path.exists()

    def _can_record_live(self) -> bool:
        if self._record_mode == "none":
            return False
        if self._record_mode == "once":
            return not self._path.exists()
        return True  # new_episodes or all

    async def start(self) -> None:
        if self._should_use_existing_cassette():
            self._loaded_cassette = load_cassette(self._path)
            self._matcher = RequestMatcher(
                self._loaded_cassette.interactions, config=self._matcher_config
            )
            self._recorded = list(self._loaded_cassette.interactions)
        else:
            if self._record_mode == "none":
                raise UnrecordedMCPCallError(
                    f"Cassette not found at {self._path} while record_mode='none'. "
                    "Re-run with --mcp-record=once to record it."
                )
            self._loaded_cassette = None
            self._matcher = RequestMatcher([], config=self._matcher_config)
            self._recorded = []

        # Only start upstream transport when recording is actually allowed/needed
        if self._record_mode == "all" or (
            self._can_record_live() and self._loaded_cassette is None
        ):
            await self._ensure_upstream_started()

    async def _ensure_upstream_started(self) -> McpTransport:
        if self._upstream is None:
            raise CassetteError(
                f"VCR needs an upstream MCP transport to record in mode {self._record_mode!r}"
            )
        if not self._upstream_started:
            await self._upstream.start()
            self._upstream_started = True
        return self._upstream

    async def send_request(
        self, request: JsonRpcRequest, *, timeout_s: float = 30.0
    ) -> JsonRpcResponse:
        scrubbed_params = (
            redact_json_object(request.params, redactor=self._redactor)
            if request.params is not None
            else None
        )
        scrubbed_req = JsonRpcRequest(id=request.id, method=request.method, params=scrubbed_params)

        if self._record_mode != "all" and self._matcher is not None:
            matched = self._matcher.match(scrubbed_req)
            if matched is not None:
                return _rebind_response_id(matched.response, request.id)
            if not self._can_record_live():
                raise UnrecordedMCPCallError(self._matcher.format_closest_mismatch(scrubbed_req))

        upstream = await self._ensure_upstream_started()
        t0 = time.perf_counter()
        live_resp = await upstream.send_request(request, timeout_s=timeout_s)
        latency_ms = (time.perf_counter() - t0) * 1000.0

        redacted_resp = redact_json_object(live_resp.to_dict(), redactor=self._redactor)
        interaction = CassetteInteraction(
            seq=len(self._recorded),
            method=request.method,
            params=scrubbed_params,
            response=redacted_resp,
            latency_ms=latency_ms,
        )
        self._recorded.append(interaction)
        self._dirty = True
        return _rebind_response_id(redacted_resp, request.id)

    async def send_notification(self, notification: JsonRpcNotification) -> None:
        if self._upstream_started and self._upstream is not None:
            await self._upstream.send_notification(notification)

    async def close(self) -> None:
        try:
            if self._upstream_started and self._upstream is not None:
                await self._upstream.close()
        finally:
            self._upstream_started = False
            if self._dirty:
                cassette = Cassette(
                    schema_version=CASSETTE_SCHEMA_VERSION,
                    metadata=CassetteMetadata(
                        server_name=self._server_name,
                        transport=self._transport_kind,
                    ),
                    interactions=tuple(self._recorded),
                )
                # Final fail-closed check on entire canonical JSON before atomic write
                self._redactor.assert_clean(cassette.to_canonical_json())
                save_cassette_atomic(cassette, self._path)
                self._dirty = False
