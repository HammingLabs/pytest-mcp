"""Process-group-isolated async stdio JSON-RPC 2.0 transport for MCP servers."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from collections import deque
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import TracebackType

from pytest_mcp.errors import ProtocolError
from pytest_mcp.protocol.jsonrpc import (
    JsonObject,
    JsonRpcErrorResponse,
    JsonRpcNotification,
    JsonRpcRequest,
    JsonRpcResponse,
    JsonRpcSuccessResponse,
    RequestId,
    parse_jsonrpc_message,
    serialize_jsonrpc_message,
)
from pytest_mcp.protocol.mcp_types import (
    DEFAULT_PROTOCOL_VERSION,
    McpInitializeResult,
    McpServerSnapshot,
    McpToolDefinition,
)


class StdioTransport:
    """Async newline-delimited JSON-RPC 2.0 transport over a child process's stdio.

    Spawns child processes in an isolated POSIX process group (`start_new_session=True`)
    and drains `stderr` into a bounded ring buffer so diagnostic output never contaminates
    JSON-RPC framing and teardown leaves zero orphaned child processes.
    """

    def __init__(
        self,
        command: Sequence[str],
        *,
        cwd: Path | str | None = None,
        env: Mapping[str, str] | None = None,
        stderr_max_lines: int = 200,
        shutdown_grace_s: float = 1.5,
    ) -> None:
        if not command:
            raise ProtocolError("StdioTransport requires a non-empty command sequence")
        self._command = list(command)
        self._cwd = str(cwd) if cwd is not None else None
        self._env = dict(env) if env is not None else None
        self._stderr_ring: deque[str] = deque(maxlen=stderr_max_lines)
        self._shutdown_grace_s = shutdown_grace_s
        self._proc: asyncio.subprocess.Process | None = None
        self._stdout_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._pending: dict[RequestId, asyncio.Future[JsonRpcResponse]] = {}
        self._write_lock = asyncio.Lock()
        self._closed = False
        self._next_id = 1

    @property
    def stderr_tail(self) -> tuple[str, ...]:
        """Return bounded recent lines captured from child stderr."""
        return tuple(self._stderr_ring)

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    async def __aenter__(self) -> StdioTransport:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def start(self) -> None:
        """Spawn the MCP server subprocess and begin reading stdout/stderr."""
        if self._proc is not None:
            return
        self._closed = False
        proc_env = os.environ.copy()
        if self._env is not None:
            proc_env.update(self._env)

        self._proc = await asyncio.create_subprocess_exec(
            *self._command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self._cwd,
            env=proc_env,
            start_new_session=(os.name == "posix"),
            limit=16 * 1024 * 1024,
        )
        self._stdout_task = asyncio.create_task(self._read_stdout_loop())
        self._stderr_task = asyncio.create_task(self._read_stderr_loop())

    async def _read_stderr_loop(self) -> None:
        assert self._proc is not None
        stderr = self._proc.stderr
        if stderr is None:
            return
        while True:
            raw = await stderr.readline()
            if not raw:
                break
            self._stderr_ring.append(raw.decode("utf-8", errors="replace").rstrip("\r\n"))

    async def _read_stdout_loop(self) -> None:
        assert self._proc is not None
        stdout = self._proc.stdout
        if stdout is None:
            return
        try:
            while True:
                raw = await stdout.readline()
                if not raw:
                    break
                line = raw.strip()
                if not line:
                    continue
                try:
                    msg = parse_jsonrpc_message(line)
                except ProtocolError as exc:
                    self._fail_all_pending(exc)
                    return
                if isinstance(msg, JsonRpcSuccessResponse | JsonRpcErrorResponse):
                    if msg.id is not None and msg.id in self._pending:
                        fut = self._pending.pop(msg.id)
                        if not fut.done():
                            fut.set_result(msg)
                    elif msg.id is None and len(self._pending) == 1:
                        only_id = next(iter(self._pending))
                        fut = self._pending.pop(only_id)
                        if not fut.done():
                            fut.set_result(msg)
                # Server notifications are ignored by default in client transport.
        finally:
            if not self._closed:
                err_hint = "; ".join(list(self._stderr_ring)[-5:])
                self._fail_all_pending(
                    ProtocolError(
                        f"MCP stdio server closed stdout unexpectedly"
                        f"{f' (stderr: {err_hint})' if err_hint else ''}"
                    )
                )

    def _fail_all_pending(self, exc: Exception) -> None:
        for req_id in list(self._pending.keys()):
            fut = self._pending.pop(req_id)
            if not fut.done():
                fut.set_exception(exc)

    async def send_request(
        self, request: JsonRpcRequest, *, timeout_s: float = 30.0
    ) -> JsonRpcResponse:
        if self._proc is None or self._proc.stdin is None:
            raise ProtocolError("StdioTransport is not started")
        if request.id in self._pending:
            raise ProtocolError(f"Duplicate in-flight JSON-RPC request id: {request.id!r}")

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[JsonRpcResponse] = loop.create_future()
        self._pending[request.id] = fut

        wire = (serialize_jsonrpc_message(request) + "\n").encode("utf-8")
        async with self._write_lock:
            self._proc.stdin.write(wire)
            await self._proc.stdin.drain()

        try:
            return await asyncio.wait_for(fut, timeout=timeout_s)
        except asyncio.TimeoutError as exc:
            self._pending.pop(request.id, None)
            raise ProtocolError(
                f"Timed out waiting {timeout_s:.1f}s for MCP response to {request.method}"
            ) from exc

    async def send_notification(self, notification: JsonRpcNotification) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise ProtocolError("StdioTransport is not started")
        wire = (serialize_jsonrpc_message(notification) + "\n").encode("utf-8")
        async with self._write_lock:
            self._proc.stdin.write(wire)
            await self._proc.stdin.drain()

    def next_request_id(self) -> int:
        rid = self._next_id
        self._next_id += 1
        return rid

    async def initialize(self, *, timeout_s: float = 15.0) -> McpInitializeResult:
        """Perform the standard MCP initialize -> notifications/initialized handshake."""
        req = JsonRpcRequest(
            id=self.next_request_id(),
            method="initialize",
            params={
                "protocolVersion": DEFAULT_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "pytest-mcp", "version": "0.1.0"},
            },
        )
        resp = await self.send_request(req, timeout_s=timeout_s)
        if isinstance(resp, JsonRpcErrorResponse):
            raise ProtocolError(f"MCP initialize failed ({resp.error.code}): {resp.error.message}")
        init_res = McpInitializeResult.from_json(resp.result)
        await self.send_notification(JsonRpcNotification(method="notifications/initialized"))
        return init_res

    async def list_tools(self, *, timeout_s: float = 15.0) -> tuple[McpToolDefinition, ...]:
        """Fetch all tools via tools/list (following nextCursor pagination if present)."""
        tools: list[McpToolDefinition] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        while True:
            params: JsonObject = {"cursor": cursor} if cursor is not None else {}
            req = JsonRpcRequest(id=self.next_request_id(), method="tools/list", params=params)
            resp = await self.send_request(req, timeout_s=timeout_s)
            if isinstance(resp, JsonRpcErrorResponse):
                raise ProtocolError(
                    f"MCP tools/list failed ({resp.error.code}): {resp.error.message}"
                )
            if not isinstance(resp.result, dict):
                raise ProtocolError("MCP tools/list result must be a JSON object")
            raw_tools = resp.result.get("tools")
            if not isinstance(raw_tools, list):
                raise ProtocolError("MCP tools/list result missing list 'tools'")
            for item in raw_tools:
                tools.append(McpToolDefinition.from_json(item))
            next_cursor = resp.result.get("nextCursor")
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        return tuple(tools)

    async def capture_snapshot(self, *, timeout_s: float = 15.0) -> McpServerSnapshot:
        """Run handshake + tools/list and return an immutable McpServerSnapshot."""
        init_res = await self.initialize(timeout_s=timeout_s)
        tools = await self.list_tools(timeout_s=timeout_s)
        return McpServerSnapshot(
            server_name=init_res.server_info.name,
            server_version=init_res.server_info.version,
            protocol_version=init_res.protocol_version,
            tools=tools,
        )

    async def close(self) -> None:
        """Deterministically terminate the child process group and cancel reader tasks."""
        self._closed = True
        self._fail_all_pending(ProtocolError("StdioTransport closed"))
        proc = self._proc
        self._proc = None

        if proc is not None:
            if proc.stdin is not None and not proc.stdin.is_closing():
                proc.stdin.close()
            if proc.returncode is None:
                self._terminate_process_group(proc, sig=signal.SIGTERM)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=self._shutdown_grace_s)
                except asyncio.TimeoutError:
                    self._terminate_process_group(proc, sig=signal.SIGKILL)
                    await proc.wait()

        for task in (self._stdout_task, self._stderr_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        self._stdout_task = None
        self._stderr_task = None

    @staticmethod
    def _terminate_process_group(proc: asyncio.subprocess.Process, *, sig: signal.Signals) -> None:
        if os.name == "posix" and proc.pid is not None:
            try:
                pgid = os.getpgid(proc.pid)
                os.killpg(pgid, sig)
                return
            except ProcessLookupError:
                return
            except PermissionError:
                pass
        try:
            if sig == signal.SIGKILL:
                proc.kill()
            else:
                proc.terminate()
        except ProcessLookupError:
            return
