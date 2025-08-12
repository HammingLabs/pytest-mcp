"""Exception hierarchy for pytest-mcp and mcp-lint."""

from __future__ import annotations


class PytestMcpError(Exception):
    """Base exception for all pytest-mcp and mcp-lint errors."""


class ProtocolError(PytestMcpError):
    """Raised when a wire frame violates JSON-RPC 2.0 or MCP lifecycle framing."""


class CassetteError(PytestMcpError):
    """Base exception for trajectory cassette I/O, schema, and replay failures."""


class RedactionError(CassetteError):
    """Raised when fail-closed secret redaction cannot safely scrub a payload."""


class UnrecordedMCPCallError(CassetteError):
    """Raised in strict offline replay when a request matches no recorded interaction."""


class ChaosInjectionError(PytestMcpError):
    """Raised on invalid chaos rule configuration or fault injection error."""


class SchemaCompressionError(PytestMcpError):
    """Raised when JSON Schema compression fails structural or equivalence checks."""


class InvariantViolationError(PytestMcpError):
    """Raised when an ExecutionTrace violates a formal LTL_f or DFA safety invariant."""

    def __init__(
        self,
        message: str,
        *,
        invariant_name: str,
        failing_step: int | None = None,
        witness: str = "",
        trace: object | None = None,
        formatted_diff: str = "",
    ) -> None:
        super().__init__(message)
        self.invariant_name = invariant_name
        self.failing_step = failing_step
        self.witness = witness
        self.trace = trace
        self.formatted_diff = formatted_diff
