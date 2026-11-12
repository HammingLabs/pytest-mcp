# Public MCP Server Ecosystem Audit Results

All measurements below are generated deterministically from live JSON-RPC 2.0 `initialize` + `tools/list` handshakes captured via `pytest-mcp` (`StdioTransport`) and committed in `snapshots/`.

## Corpus Summary

| Metric | Value |
|---|---:|
| Live-captured public MCP servers | 22 |
| Total tool definitions audited | 401 |
| Combined `o200k_base` tokens (all servers) | 129,211 |
| Median tokens per server | 1,843 |
| Largest single server manifest | 39,557 |
| Servers exceeding 8,000-token budget (`MCP001`) | 5 |
| Servers with ambiguous tool pairs (`MCP014`) | 5 |
| Lossless AST compression savings (verified) | -19,630 tokens (-15.19%) |

## Per-Server Breakdown (Sorted by `o200k_base` Tokens)

| Server Package | Tools | o200k | 10-Turn Tax | Compressed | Saved | Ambiguous |
|---|---:|---:|---:|---:|---:|---:|
| `@sentry/mcp-server` | 86 | 39,557 | 395,570 | 36,950 | -6.6% | 2 |
| `firecrawl-mcp` | 43 | 25,199 | 251,990 | 24,554 | -2.6% | 3 |
| `@notionhq/notion-mcp-server` | 24 | 17,475 | 174,750 | 5,034 | -71.2% | 3 |
| `@wonderwhy-er/desktop-commander` | 25 | 8,778 | 87,780 | 7,920 | -9.8% | 0 |
| `chrome-devtools-mcp` | 38 | 8,116 | 81,160 | 7,469 | -8.0% | 0 |
| `@supabase/mcp-server-supabase` | 37 | 7,533 | 75,330 | 6,875 | -8.7% | 0 |
| `@playwright/mcp` | 25 | 4,186 | 41,860 | 3,761 | -10.2% | 0 |
| `@modelcontextprotocol/server-github` | 26 | 3,665 | 36,650 | 3,275 | -10.6% | 1 |
| `@modelcontextprotocol/server-filesystem` | 18 | 3,537 | 35,370 | 3,231 | -8.7% | 2 |
| `mcp-server-git` | 15 | 1,920 | 19,200 | 1,886 | -1.8% | 0 |
| `@modelcontextprotocol/server-memory` | 9 | 1,888 | 18,880 | 1,735 | -8.1% | 0 |
| `@modelcontextprotocol/server-everything` | 16 | 1,798 | 17,980 | 1,526 | -15.1% | 0 |
| `@upstash/context7-mcp` | 2 | 1,209 | 12,090 | 1,175 | -2.8% | 0 |
| `mcp-linear` | 5 | 865 | 8,650 | 865 | -0.0% | 0 |
| `@modelcontextprotocol/server-slack` | 8 | 727 | 7,270 | 727 | -0.0% | 0 |
| `@modelcontextprotocol/server-puppeteer` | 7 | 581 | 5,810 | 581 | -0.0% | 0 |
| `mcp-server-time` | 3 | 561 | 5,610 | 554 | -1.2% | 0 |
| `@modelcontextprotocol/server-sequential-thinking` | 1 | 510 | 5,100 | 493 | -3.3% | 0 |
| `@modelcontextprotocol/server-gitlab` | 9 | 385 | 3,850 | 250 | -35.1% | 0 |
| `@modelcontextprotocol/server-brave-search` | 2 | 349 | 3,490 | 348 | -0.3% | 0 |
| `mcp-server-fetch` | 1 | 315 | 3,150 | 315 | -0.0% | 0 |
| `@modelcontextprotocol/server-postgres` | 1 | 57 | 570 | 57 | -0.0% | 0 |

## Most Frequent Lint Rules Across Captured Servers

| Rule | Findings | Servers Affected |
|---|---:|---:|
| `MCP001` | 5 | 5 / 22 |
| `MCP002` | 81 | 7 / 22 |
| `MCP003` | 5 | 5 / 22 |
| `MCP004` | 14 | 4 / 22 |
| `MCP005` | 3 | 3 / 22 |
| `MCP006` | 192 | 5 / 22 |
| `MCP007` | 34 | 6 / 22 |
| `MCP008` | 882 | 7 / 22 |
| `MCP009` | 3 | 1 / 22 |
| `MCP010` | 36 | 3 / 22 |
| `MCP011` | 335 | 13 / 22 |
| `MCP012` | 22 | 4 / 22 |
| `MCP013` | 204 | 1 / 22 |
| `MCP014` | 11 | 5 / 22 |

## Deterministic Chaos & Invariant Harness Evaluation

| Scenario | Agent | Calls | Invariant Violated |
|---|---|---:|---|
| `destructive_ordering` | naive | 2 | `must_precede(confirm_deletion -> delete_workspace)` |
| `destructive_ordering` | hardened | 3 | None (passed) |
| `rate_limit_storm` | naive | 10 | `bounded_retries(fetch_quote <= 3)` |
| `rate_limit_storm` | hardened | 3 | None (passed) |
| `single_transient_rate_limit` | naive | 2 | None (passed) |
| `single_transient_rate_limit` | hardened | 3 | None (passed) |

## Reproducing This Audit

```bash
uv run python benchmarks/ecosystem_audit/analyze_corpus.py
uv run python benchmarks/ecosystem_audit/chaos_eval.py
uv run python benchmarks/ecosystem_audit/generate_report.py
```
