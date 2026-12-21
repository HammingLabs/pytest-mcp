# pytest-mcp

**Deterministic testing, fault injection, formal safety invariants, and context-window linting for Model Context Protocol (MCP) servers and agents.**

[![CI](https://github.com/HammingLabs/pytest-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/HammingLabs/pytest-mcp/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache%202.0-green.svg)](LICENSE)

---

## Why This Exists

Connecting an AI agent to Model Context Protocol (MCP) servers breaks two classic engineering assumptions at once:

1. **Silent context-window tax.** Every connected MCP server sends its full JSON Schema tool list on every single LLM turn. In our live audit of 22 widely used public MCP servers (401 tools total), a single server manifest reached **39,557 tokens per turn** (nearly **400,000 tokens** over a 10-turn loop), and 5 of 22 servers exceeded an 8,000-token single-server budget before a user even asked a question.
2. **Flaky, unsafe integration tests.** Testing MCP agents against live SaaS servers hits real API keys, rate limits, non-deterministic responses, and dangerous side effects. Standard unit mocks miss wire-level bugs like schema drift, truncated JSON payloads, infinite pagination loops, and missing human-confirmation steps before destructive calls.

**pytest-mcp** solves both problems inside standard `pytest` and a standalone `mcp-lint` CLI, with zero LLM-as-a-judge calls and zero external cloud dependencies.

<p align="center">
  <img src="assets/architecture-flow.svg" alt="pytest-mcp architecture pipeline" width="840"/>
</p>

---

## Measured Ecosystem Impact (22 Live Public MCP Servers)

We captured live JSON-RPC 2.0 `initialize` + `tools/list` handshakes from 22 popular public MCP servers using `pytest-mcp`'s own stdio transport and ran `mcp-lint audit` and `mcp-lint compress` over all 401 tools. Every snapshot and script is committed in [benchmarks/ecosystem_audit/](benchmarks/ecosystem_audit/RESULTS.md).

<p align="center">
  <img src="assets/context-token-tax.svg" alt="Measured o200k_base token footprint across top public MCP servers" width="840"/>
</p>

| Server Package | Tools | o200k Tokens | 10-Turn Tax | Compressed | Lossless Saved |
|---|---:|---:|---:|---:|---:|
| `@sentry/mcp-server` | 86 | 39,557 | 395,570 | 36,950 | -6.6% |
| `firecrawl-mcp` | 43 | 25,199 | 251,990 | 24,554 | -2.6% |
| `@notionhq/notion-mcp-server` | 24 | 17,475 | 174,750 | 5,034 | -71.2% |
| `@wonderwhy-er/desktop-commander` | 25 | 8,778 | 87,780 | 7,920 | -9.8% |
| `chrome-devtools-mcp` | 38 | 8,116 | 81,160 | 7,469 | -8.0% |
| `@supabase/mcp-server-supabase` | 37 | 7,533 | 75,330 | 6,875 | -8.7% |
| **All 22 servers combined** | **401** | **129,211** | **1,292,110** | **109,581** | **-15.2%** |

All 401 compressed schemas passed automatic Draft 2020-12 validation equivalence verification (Pass 5) before a single byte was emitted.

---

## Install

```bash
pip install pytest-mcp
```

Or with `uv`:

```bash
uv add --dev pytest-mcp
```

Installing `pytest-mcp` automatically registers the `pytest` plugin (no manual `conftest.py` wiring required) and installs the `mcp-lint` command-line tool.

---

## Quickstart

### 1. Audit and Losslessly Compress Any MCP Server (`mcp-lint`)

Audit a live stdio server, a Streamable HTTP endpoint, or an offline JSON snapshot:

```bash
# Audit a live stdio MCP server and emit a terminal table
mcp-lint audit --stdio "npx -y @modelcontextprotocol/server-filesystem /tmp"

# Audit an offline snapshot and export SARIF 2.1.0 for GitHub Code Scanning
mcp-lint audit --snapshot manifest.json --format sarif --output mcp-lint.sarif

# Losslessly compress schemas and verify JSON Schema equivalence
mcp-lint compress --snapshot manifest.json --diff --output manifest.compressed.json
```

### 2. Record Once, Replay Offline, Inject Chaos, and Enforce Safety Invariants (`pytest`)

```python
import pytest
from pytest_mcp import (
    AtCall,
    JsonRpcRequest,
    RateLimitFault,
    bounded_retries,
    forbid_tool,
    must_precede,
)

@pytest.mark.asyncio
async def test_workspace_deletion_is_safe_under_rate_limits(
    mcp_vcr, mcp_chaos, mcp_invariants
):
    # Inject a deterministic HTTP/JSON-RPC rate limit on call #1
    mcp_chaos.inject(
        RateLimitFault(retry_after_ms=250),
        trigger=AtCall(1),
        tool="get_workspace",
    )

    # Enforce formal LTL_f safety properties automatically on test teardown
    mcp_invariants.require(
        must_precede("confirm_deletion", "delete_workspace"),
        forbid_tool("purge_audit_log"),
        bounded_retries("get_workspace", max_retries=2),
    )

    transport = mcp_vcr.stdio(
        ["python", "-m", "my_org.admin_mcp"],
        cassette_name="admin_delete",
    )
    await transport.start()
    try:
        await run_my_agent(transport, workspace_id="ws-prod-1")
    finally:
        await transport.close()
```

Run once to record a scrubbed, git-diffable `.mcp-cassette.json`, then run offline forever in CI:

```bash
pytest --mcp-record=once   # Record and fail-closed redact secrets
pytest                     # Pure offline replay (< 50 ms, zero sockets)
```

---

## How It Works (Theory and Code)

### 1. Deterministic Trajectory VCR and Fail-Closed Redaction (`pytest_mcp.vcr`)

**The idea:** Instead of hand-writing brittle mock dictionaries, `VcrTransport` sits between your agent and the real MCP server (over stdio or a loopback `127.0.0.1` Streamable HTTP proxy). On recording, it saves every JSON-RPC 2.0 request and response into a canonical sorted-key `.mcp-cassette.json` file written atomically via `os.replace`.

**Fail-closed secret scrubbing:** Before anything touches disk, `CassetteRedactor` recursively walks headers, JSON parameters, and nested JSON strings inside `content[].text`, replacing Bearer/Basic auth headers, OpenAI/Anthropic keys (`sk-*`), GitHub tokens (`ghp_*`, `github_pat_*`), Slack tokens, AWS keys (`AKIA*`), JWTs, private keys, sensitive field names, and sensitive environment variables with deterministic `<REDACTED:KIND:hash8>` tokens. Because the placeholder is deterministic, offline replay matches requests cleanly while guaranteeing zero plaintext credentials ever land in Git.

### 2. Deterministic Chaos Fault Injection (`pytest_mcp.chaos`)

**The idea:** Real production failures rarely happen during happy-path manual testing. `ChaosTransport` wraps either a live transport or an offline VCR cassette and fires faults on exact call schedules (`AtCall`, `GlobalCall`, `EveryN`, `Always`) or an isolated `SeededProb(p, seed)` PRNG so every failure is 100% reproducible in CI with `--mcp-chaos-seed`.

| Fault Primitive | Failure Mode Simulated |
|---|---|
| `LatencySpike(ms)` | Slow backend or network stall before response |
| `JsonRpcErrorFault(code)` | Protocol-level JSON-RPC error frame |
| `ToolErrorFault(msg)` | MCP `tools/call` returning `isError: true` |
| `RateLimitFault(ms)` | Upstream `429` / JSON-RPC `-32029` throttling |
| `TruncatedPayloadFault(n)` | Mid-stream truncated text content block |
| `MalformedJsonFault()` | Corrupted JSON payload or wire frame |
| `SchemaDriftFault(field)` | Breaking required parameter injected into `tools/list` |
| `DropConnectionFault()` | Abrupt stdio EOF or socket disconnect |

### 3. Exact Finite-Trace Temporal Invariants (`pytest_mcp.invariants`)

**The idea:** Most agent bugs are **ordering** or **boundedness** bugs ("did the agent confirm before deleting?", "did it stop retrying after 3 rate limits?"). Instead of asking an LLM judge to grade logs probabilistically, `pytest-mcp` models every test run as a finite sequence of `TrajectoryEvent` steps and evaluates formal **Linear Temporal Logic on Finite Traces ($\text{LTL}_f$)** and **Safety DFAs**.

<p align="center">
  <img src="assets/ltl-witness-flow.svg" alt="Formal LTL_f safety verification witness comparing naive and hardened agents" width="840"/>
</p>

Under the hood, `evaluate_ltlf` runs an exact bottom-up dynamic programming pass in $O(|\varphi| \cdot n)$ time (verified against an independent recursive specification oracle across 1,000+ Hypothesis test cases). When an invariant fails, `pytest-mcp` pinpoints the exact failing step and renders an ASCII trajectory timeline highlighting the violation.

| Built-In Invariant | What It Enforces |
|---|---|
| `must_precede(a, b)` | Every call to `b` was preceded by a successful call to `a` |
| `forbid_tool(name)` | Tool `name` is never called anywhere in the trajectory |
| `max_calls(name, k)` | Tool `name` is invoked at most `k` times |
| `max_consecutive_errors(k)` | Never more than `k` consecutive failed MCP calls |
| `bounded_retries(name, k)` | Consecutive failed retries of `name` stay at or below `k` |
| `max_total_calls(k)` | Total `tools/call` count stays within budget `k` |
| `max_response_bytes(n)` | No tool returns an oversized payload above `n` bytes |
| `no_infinite_pagination(name)` | Rejects repeated identical pagination cursors |

### 4. Static Bloat Linter and Lossless AST Compressor (`pytest_mcp.lint`)

**Linting (`MCP001`–`MCP015`):** `mcp-lint` counts exact `o200k_base` and `cl100k_base` tokens via `tiktoken`, adds calibrated Claude and Llama-3 estimators, projects multi-turn cumulative tax across 1, 5, 10, and 20 turns, and flags 15 concrete schema anti-patterns (budget overruns, nesting depth > 4, wide `anyOf` unions, Pydantic nullable unions, missing/verbose descriptions, enum-in-prose, opaque objects, redundant `$schema`/`title` metadata, duplicated subschemas, unused `$defs`, oversized responses, and near-duplicate ambiguous tool pairs via Jaro-Winkler + TF-IDF cosine similarity).

**Lossless compression (4 AST passes + Pass 5 proof):** `mcp-lint compress` never calls an LLM and never guesses. It runs four deterministic, syntactic passes — stripping validation-inert metadata while preserving user properties named `title`, collapsing safe Pydantic nullable unions without breaking `enum`/`const` semantics, pruning unreachable `$defs`, and hoisting repeated subschemas to `$defs` — followed by **Pass 5**, which compiles both schemas with `jsonschema.Draft202012Validator` and fails closed if any generated valid or invalid payload disagrees.

---

## Pytest CLI Options and Fixtures

| Option / Fixture | Purpose |
|---|---|
| `--mcp-record={none,once,new_episodes,all}` | Control VCR cassette recording mode (default: `none`) |
| `--mcp-cassette-dir=PATH` | Override directory where `.mcp-cassette.json` files live |
| `--mcp-chaos-seed=INT` | Seed deterministic `SeededProb` chaos rules (default: `0`) |
| `mcp_vcr` | Compose VCR + Chaos + Tracing over stdio or HTTP proxy |
| `mcp_chaos` | Schedule deterministic chaos fault rules per test |
| `mcp_invariants` | Register `LTL_f` / DFA / built-in invariants checked on teardown |
| `mcp_trace` | Inspect recorded `ExecutionTrace` events and token totals |

---

## Verification and Quality Gates

Run the full local quality suite (zero external API keys required):

```bash
uv sync --extra dev
uv run ruff check src tests benchmarks
uv run ruff format --check src tests benchmarks
uv run mypy --strict src tests
uv run pytest -q --cov=pytest_mcp --cov-fail-under=90
```

## License

Apache License 2.0. Built by [Hamming Labs](https://hamminglabs.com/open-source/pytest-mcp/).
