# Contributing to `pytest-mcp`

Contributions, bug reports, and benchmark additions are welcome.

## Development Setup

```bash
uv sync --all-extras
```

## Verification Gates

Every pull request must pass all checks below with exit code 0:

```bash
uv run ruff check src tests benchmarks
uv run ruff format --check src tests benchmarks
uv run mypy --strict src tests
uv run pytest -q --cov=pytest_mcp --cov-fail-under=90
```

## Guidelines

- Follow Conventional Commits (`feat(lint): ...`, `fix(vcr): ...`, `test(invariants): ...`).
- Keep all tests 100% offline against the built-in mock MCP servers under `tests/fixtures/servers/`.
- Never commit real credentials or unredacted cassettes.
- Preserve strict `mypy --strict` typing and JSON Schema validation equivalence for every compressor pass.
