# Changelog

All notable changes to `pytest-mcp` are documented in this file.

## [0.1.0] - 2026-12-21

### Added
- **Protocol layer (`pytest_mcp.protocol`)**: Strict JSON-RPC 2.0 framing, MCP 2024-11-05 & 2025-03-26 models, process-group-isolated async `StdioTransport` (16 MiB line framing + stderr ring buffer), `StreamableHttpTransport` (JSON + SSE + `Mcp-Session-Id`), and offline snapshot loader.
- **Static linter & lossless compressor (`mcp-lint`)**: Multi-tokenizer accounting (`o200k_base`, `cl100k_base`, calibrated `claude_est`/`llama3_est`), multi-turn cumulative tax projections, 15 lint rules (`MCP001`–`MCP015`), zero-ML Jaro-Winkler + TF-IDF tool ambiguity detector, 4-pass lossless JSON Schema AST compressor with Pass 5 Draft 2020-12 equivalence gate, and table/JSON/Markdown/SARIF 2.1.0 reporters.
- **Deterministic Trajectory VCR (`pytest_mcp.vcr`)**: Canonical `.mcp-cassette.json` v1.0 format with atomic writes, fail-closed recursive secret redactor, sequential request matcher (`exact`/`subset`/`ignore_fields` + closest-candidate diffs), zero-socket `ReplayTransport`, and loopback `127.0.0.1` HTTP VCR proxy.
- **Chaos fault-injection engine (`pytest_mcp.chaos`)**: Deterministic triggers (`AtCall`, `GlobalCall`, `EveryN`, `Always`, `SeededProb`) and 8 fault primitives (`LatencySpike`, `JsonRpcErrorFault`, `ToolErrorFault`, `RateLimitFault`, `TruncatedPayloadFault`, `MalformedJsonFault`, `SchemaDriftFault`, `DropConnectionFault`).
- **Formal trajectory invariants (`pytest_mcp.invariants`)**: Exact $O(|\varphi|\cdot n)$ bottom-up finite-trace $\text{LTL}_f$ evaluator, `SafetyDFA`, 8 built-in invariants (`must_precede`, `forbid_tool`, `max_calls`, `max_consecutive_errors`, `bounded_retries`, `max_total_calls`, `max_response_bytes`, `no_infinite_pagination`), and ASCII trajectory witness/diff reporting.
- **Pytest plugin (`pytest_mcp.plugin`)**: Auto-discovered `pytest11` plugin registering `mcp_vcr`, `mcp_chaos`, `mcp_invariants`, `mcp_trace`, CLI options, and automatic teardown invariant verification.
- **Empirical audit (`benchmarks/ecosystem_audit`)**: Reproducible live `tools/list` audit of 22 public MCP servers (401 tools, 129,211 `o200k_base` tokens, -15.19% verified lossless compression).
