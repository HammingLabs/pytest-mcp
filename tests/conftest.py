"""Shared pytest fixtures for offline mock MCP servers."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.fixtures.servers.adversarial_server import AdversarialMcpServer
from tests.fixtures.servers.bloated_server import BloatedMcpServer
from tests.fixtures.servers.clean_server import CleanMcpServer
from tests.fixtures.servers.flaky_server import FlakyMcpServer

REPO_ROOT = Path(__file__).resolve().parent.parent


def server_stdio_cmd(module_name: str) -> list[str]:
    """Return a deterministic Python command to launch a mock MCP server over stdio."""
    return [sys.executable, "-m", f"tests.fixtures.servers.{module_name}"]


@pytest.fixture
async def clean_http_url() -> AsyncIterator[str]:
    server = CleanMcpServer(use_sse=False)
    url = await server.start_http()
    try:
        yield url
    finally:
        await server.stop_http()


@pytest.fixture
async def clean_sse_url() -> AsyncIterator[str]:
    server = CleanMcpServer(use_sse=True)
    url = await server.start_http()
    try:
        yield url
    finally:
        await server.stop_http()


@pytest.fixture
async def bloated_http_url() -> AsyncIterator[str]:
    server = BloatedMcpServer(use_sse=False)
    url = await server.start_http()
    try:
        yield url
    finally:
        await server.stop_http()


@pytest.fixture
async def flaky_http_server() -> AsyncIterator[FlakyMcpServer]:
    server = FlakyMcpServer(use_sse=False)
    await server.start_http()
    try:
        yield server
    finally:
        await server.stop_http()


@pytest.fixture
async def adversarial_http_server() -> AsyncIterator[AdversarialMcpServer]:
    server = AdversarialMcpServer(use_sse=False)
    await server.start_http()
    try:
        yield server
    finally:
        await server.stop_http()
