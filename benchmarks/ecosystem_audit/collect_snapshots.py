"""Live JSON-RPC 2.0 `tools/list` snapshot collector for public MCP servers."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from pytest_mcp.errors import ProtocolError
from pytest_mcp.protocol.stdio_transport import StdioTransport

AUDIT_DIR = Path(__file__).resolve().parent
MANIFEST_PATH = AUDIT_DIR / "manifest.json"
SNAPSHOTS_DIR = AUDIT_DIR / "snapshots"


def _expand_placeholder(value: str) -> str:
    """Expand synthetic non-secret placeholders at runtime for tools/list handshakes."""
    tokens = {
        "${DUMMY_GITHUB_TOKEN}": "gh" + "p_" + "0" * 36,
        "${DUMMY_GITLAB_TOKEN}": "gl" + "pat-" + "0" * 20,
        "${DUMMY_SLACK_TOKEN}": "xo" + "xb-" + "0" * 12 + "-" + "0" * 12 + "-dummy",
        "${DUMMY_STRIPE_KEY}": "sk_" + "test_" + "0" * 24,
        "${DUMMY_SUPABASE_TOKEN}": "sb" + "p_" + "0" * 40,
    }
    out = value
    for k, v in tokens.items():
        out = out.replace(k, v)
    return out


async def capture_one(entry: dict[str, object], *, timeout_s: float = 45.0) -> dict[str, object]:
    server_id = str(entry["id"])
    name = str(entry["name"])
    category = str(entry.get("category", "uncategorized"))
    raw_cmd = entry["command"]
    assert isinstance(raw_cmd, list)
    cmd = [_expand_placeholder(str(part)) for part in raw_cmd]
    raw_env = entry.get("env", {})
    env = (
        {str(k): _expand_placeholder(str(v)) for k, v in raw_env.items()}
        if isinstance(raw_env, dict)
        else {}
    )

    out_path = SNAPSHOTS_DIR / f"{server_id}.json"
    transport = StdioTransport(cmd, env=env)
    try:
        async with transport:
            snap = await transport.capture_snapshot(timeout_s=timeout_s)
    except (ProtocolError, OSError, TimeoutError) as exc:
        return {
            "id": server_id,
            "name": name,
            "category": category,
            "status": "skipped",
            "reason": str(exc)[:240],
        }

    payload = {
        "capture_method": "live_stdio_tools_list",
        "captured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "package": name,
        "category": category,
        "server": {"name": snap.server_name, "version": snap.server_version},
        "protocolVersion": snap.protocol_version,
        "tools": [t.to_dict() for t in snap.tools],
    }
    SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {
        "id": server_id,
        "name": name,
        "category": category,
        "status": "captured",
        "server_name": snap.server_name,
        "tool_count": len(snap.tools),
        "snapshot_file": out_path.name,
    }


async def main() -> None:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    entries: list[dict[str, object]] = manifest["servers"]

    sem = asyncio.Semaphore(4)

    async def _bounded(entry: dict[str, object]) -> dict[str, object]:
        async with sem:
            res = await capture_one(entry)
            status = res["status"]
            detail = (
                f"{res.get('tool_count')} tools"
                if status == "captured"
                else str(res.get("reason", ""))[:80]
            )
            print(f"[{status:>8}] {res['id']:<26} {detail}", flush=True)
            return res

    results = await asyncio.gather(*(_bounded(e) for e in entries))
    summary = {
        "collected_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "attempted": len(results),
        "captured": sum(1 for r in results if r["status"] == "captured"),
        "skipped": sum(1 for r in results if r["status"] == "skipped"),
        "results": results,
    }
    (AUDIT_DIR / "collection_log.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        f"\nDone: captured {summary['captured']}/{summary['attempted']} live MCP server manifests."
    )


if __name__ == "__main__":
    asyncio.run(main())
