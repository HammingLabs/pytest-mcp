"""Loopback Streamable HTTP VCR proxy bound strictly to 127.0.0.1:<ephemeral>."""

from __future__ import annotations

from pathlib import Path
from types import TracebackType

from aiohttp import web

from pytest_mcp.errors import UnrecordedMCPCallError
from pytest_mcp.protocol.http_transport import StreamableHttpTransport
from pytest_mcp.protocol.jsonrpc import (
    JsonRpcErrorObject,
    JsonRpcErrorResponse,
    JsonRpcNotification,
    JsonRpcRequest,
    parse_jsonrpc_message,
    serialize_jsonrpc_message,
)
from pytest_mcp.vcr.matcher import MatcherConfig
from pytest_mcp.vcr.redactor import CassetteRedactor
from pytest_mcp.vcr.replay import RecordMode, VcrTransport


class LoopbackHttpVcrProxy:
    """Local 127.0.0.1 HTTP MCP proxy that records/replays JSON-RPC traffic to a cassette."""

    def __init__(
        self,
        cassette_path: Path | str,
        *,
        upstream_url: str | None = None,
        record_mode: RecordMode = "none",
        server_name: str = "http-mcp-server",
        matcher_config: MatcherConfig | None = None,
        redactor: CassetteRedactor | None = None,
    ) -> None:
        upstream = StreamableHttpTransport(upstream_url) if upstream_url is not None else None
        self._vcr = VcrTransport(
            cassette_path,
            upstream=upstream,
            record_mode=record_mode,
            server_name=server_name,
            transport_kind="http",
            matcher_config=matcher_config,
            redactor=redactor,
        )
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._url: str | None = None

    @property
    def url(self) -> str:
        if self._url is None:
            raise RuntimeError("LoopbackHttpVcrProxy has not been started")
        return self._url

    async def __aenter__(self) -> LoopbackHttpVcrProxy:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def start(self) -> str:
        await self._vcr.start()
        app = web.Application()
        app.router.add_post("/mcp", self._handle_post)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, host="127.0.0.1", port=0)
        await self._site.start()
        sockets_obj: object = (
            getattr(self._site._server, "sockets", None) if self._site._server is not None else None
        )
        if not isinstance(sockets_obj, list | tuple) or not sockets_obj:
            raise RuntimeError("LoopbackHttpVcrProxy failed to bind 127.0.0.1 ephemeral port")
        port = int(sockets_obj[0].getsockname()[1])
        self._url = f"http://127.0.0.1:{port}/mcp"
        return self._url

    async def _handle_post(self, request: web.Request) -> web.Response:
        body = await request.read()
        msg = parse_jsonrpc_message(body)
        if isinstance(msg, JsonRpcNotification):
            await self._vcr.send_notification(msg)
            return web.Response(status=202)
        if not isinstance(msg, JsonRpcRequest):
            return web.Response(status=400, text="Expected JSON-RPC request")

        try:
            resp = await self._vcr.send_request(msg)
        except UnrecordedMCPCallError as exc:
            err = JsonRpcErrorResponse(
                id=msg.id,
                error=JsonRpcErrorObject(code=-32099, message=str(exc)),
            )
            return web.Response(
                status=404,
                text=serialize_jsonrpc_message(err),
                content_type="application/json",
            )
        return web.Response(
            status=200,
            text=serialize_jsonrpc_message(resp),
            content_type="application/json",
        )

    async def close(self) -> None:
        try:
            if self._runner is not None:
                await self._runner.cleanup()
        finally:
            self._runner = None
            self._site = None
            self._url = None
            await self._vcr.close()
