"""pytest-mcp: deterministic MCP trajectory testing and mcp-lint schema auditor."""

from __future__ import annotations

from pytest_mcp.errors import (
    CassetteError,
    ChaosInjectionError,
    InvariantViolationError,
    ProtocolError,
    PytestMcpError,
    RedactionError,
    SchemaCompressionError,
    UnrecordedMCPCallError,
)

__version__ = "0.1.0"

__all__ = [
    "CassetteError",
    "ChaosInjectionError",
    "InvariantViolationError",
    "ProtocolError",
    "PytestMcpError",
    "RedactionError",
    "SchemaCompressionError",
    "UnrecordedMCPCallError",
    "__version__",
]
