# Changelog

All notable changes to `pytest-mcp` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-21

### Added
- **Protocol Core (`pytest_mcp.protocol`):** Strict JSON-RPC 2.0 wire models (`JsonValue`, `JsonRpcRequest`, `JsonRpcNotification`, `JsonRpcSuccessResponse`, `JsonRpcErrorResponse`), MCP `2024-11-05` & `2025-03-26` types, process-group-isolated `StdioTransport`, `StreamableHttpTransport` (HTTP + legacy SSE), and offline `SnapshotTransport`.
- **Context-Bloat Linter & Compressor (`mcp-lint`):** Multi-tokenizer context tax meter (`o200k_base`, `cl100k_base`, calibrated Anthropic Claude and Llama-3 profiles), all 15 lint rules (`MCP001`–`MCP015`), intra- and cross-server ambiguity collision scorer, 4-pass lossless JSON Schema AST compressor with validation-equivalence gate, and table/JSON/Markdown/SARIF reporters.
- **Trajectory VCR (`pytest_mcp.vcr`):** Versioned `.mcp-cassette.json` v1.0 schema with atomic writes, fail-closed recursive `SecretRedactor`, canonical request matcher (`exact`, `subset`, `ignore_fields`, sequential indexing), transparent stdio & loopback HTTP proxies, and strict fail-closed offline replay (`UnrecordedMCPCallError`).
- **Chaos & Formal Invariants (`pytest_mcp.chaos`, `pytest_mcp.invariants`):** 8 deterministic chaos fault primitives (`HttpStatusFault`, `JsonRpcErrorFault`, `TimeoutFault`, `TruncatedJsonFault`, `MalformedFrameFault`, `EmptyPayloadFault`, `StaleStateFault`, `SchemaDriftFault`), bounded $\text{LTL}_f$ $O(|\varphi|\cdot n)$ DP evaluator, `SafetyDFA` online monitors, and built-in invariants (`MaxToolCalls`, `MaxTokenSpend`, `NoRepeatCycle`, `RequiresPreceding`, `ForbiddenSequence`, `BoundedFaultRecovery`, `ToolAllowlist`, `ToolDenylist`).
- **`pytest11` Plugin (`pytest_mcp.plugin`):** `mcp_vcr`, `mcp_chaos`, `mcp_invariants`, `mcp_trace` fixtures, CLI flags (`--mcp-record-mode`, `--mcp-cassette-dir`, `--mcp-strict-offline`), markers, and deterministic ASCII trajectory diff reporter.
- **Empirical Audit (`benchmarks/top100_audit/`):** Reproducible 100-server MCP schema audit, multi-server stack context burn analysis, lossless compression benchmark, and chaos-resilience evaluation.
