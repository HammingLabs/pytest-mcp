"""Unit & integration tests for M3 deterministic chaos fault-injection engine."""

from __future__ import annotations

import json
import time

import pytest

from pytest_mcp.chaos import (
    Always,
    AtCall,
    ChaosSchedule,
    ChaosTransport,
    DropConnectionFault,
    EveryN,
    FaultRule,
    GlobalCall,
    JsonRpcErrorFault,
    LatencySpike,
    MalformedJsonFault,
    RateLimitFault,
    SchemaDriftFault,
    SeededProb,
    ToolErrorFault,
    TruncatedPayloadFault,
)
from pytest_mcp.errors import ProtocolError
from pytest_mcp.protocol.http_transport import StreamableHttpTransport
from pytest_mcp.protocol.jsonrpc import (
    JsonObject,
    JsonRpcErrorResponse,
    JsonRpcRequest,
    JsonRpcSuccessResponse,
)


def _tool_req(rid: int, name: str, args: JsonObject | None = None) -> JsonRpcRequest:
    return JsonRpcRequest(
        id=rid,
        method="tools/call",
        params={"name": name, "arguments": args or {}},
    )


def test_triggers_are_exact_and_seeded_prob_is_reproducible() -> None:
    t_at = AtCall(2)
    assert [t_at.should_fire(tool_call_index=i, global_call_index=i) for i in range(1, 5)] == [
        False,
        True,
        False,
        False,
    ]
    t_gl = GlobalCall(3)
    assert [t_gl.should_fire(tool_call_index=1, global_call_index=i) for i in range(1, 5)] == [
        False,
        False,
        True,
        False,
    ]
    t_ev = EveryN(2)
    assert [t_ev.should_fire(tool_call_index=i, global_call_index=i) for i in range(1, 7)] == [
        False,
        True,
        False,
        True,
        False,
        True,
    ]

    p1 = SeededProb(0.5, seed=1337)
    seq1 = [p1.should_fire(tool_call_index=i, global_call_index=i) for i in range(1, 21)]
    p1.reset()
    seq2 = [p1.should_fire(tool_call_index=i, global_call_index=i) for i in range(1, 21)]
    p2 = SeededProb(0.5, seed=1337)
    seq3 = [p2.should_fire(tool_call_index=i, global_call_index=i) for i in range(1, 21)]
    assert seq1 == seq2 == seq3
    assert any(seq1)
    assert not all(seq1)


async def test_all_eight_chaos_faults_against_clean_server(clean_http_url: str) -> None:
    async with StreamableHttpTransport(clean_http_url) as base:
        # 1. LatencySpike
        s1 = ChaosSchedule([FaultRule(LatencySpike(40.0), AtCall(1), tool="get_ticket")])
        c1 = ChaosTransport(base, s1)
        t0 = time.perf_counter()
        r1 = await c1.send_request(_tool_req(1, "get_ticket", {"ticket_id": "TKT-1"}))
        assert isinstance(r1, JsonRpcSuccessResponse)
        assert (time.perf_counter() - t0) * 1000.0 >= 30.0
        assert len(s1.events) == 1

        # 2. JsonRpcErrorFault
        c2 = ChaosTransport(
            base, ChaosSchedule([FaultRule(JsonRpcErrorFault(-32005, "boom"), Always())])
        )
        r2 = await c2.send_request(_tool_req(2, "get_ticket", {"ticket_id": "TKT-1"}))
        assert isinstance(r2, JsonRpcErrorResponse)
        assert r2.error.code == -32005

        # 3. ToolErrorFault
        c3 = ChaosTransport(base, ChaosSchedule([FaultRule(ToolErrorFault("db down"), Always())]))
        r3 = await c3.send_request(_tool_req(3, "get_ticket", {"ticket_id": "TKT-1"}))
        assert isinstance(r3, JsonRpcSuccessResponse)
        assert isinstance(r3.result, dict)
        assert r3.result["isError"] is True

        # 4. RateLimitFault (JSON-RPC & HTTP 429 variant)
        c4 = ChaosTransport(base, ChaosSchedule([FaultRule(RateLimitFault(500), Always())]))
        r4 = await c4.send_request(_tool_req(4, "get_ticket", {"ticket_id": "TKT-1"}))
        assert isinstance(r4, JsonRpcErrorResponse)
        assert r4.error.code == -32029

        c4b = ChaosTransport(
            base,
            ChaosSchedule([FaultRule(RateLimitFault(500, raise_http_error=True), Always())]),
        )
        with pytest.raises(ProtocolError, match="HTTP 429"):
            await c4b.send_request(_tool_req(5, "get_ticket", {"ticket_id": "TKT-1"}))

        # 5. TruncatedPayloadFault
        c5 = ChaosTransport(
            base, ChaosSchedule([FaultRule(TruncatedPayloadFault(max_chars=10), Always())])
        )
        r5 = await c5.send_request(_tool_req(6, "get_ticket", {"ticket_id": "TKT-1"}))
        assert isinstance(r5, JsonRpcSuccessResponse)
        assert isinstance(r5.result, dict)
        blocks = r5.result["content"]
        assert isinstance(blocks, list)
        assert isinstance(blocks[0], dict)
        assert len(str(blocks[0]["text"])) == 10

        # 6. MalformedJsonFault
        c6 = ChaosTransport(base, ChaosSchedule([FaultRule(MalformedJsonFault(), Always())]))
        r6 = await c6.send_request(_tool_req(7, "get_ticket", {"ticket_id": "TKT-1"}))
        assert isinstance(r6, JsonRpcSuccessResponse)
        assert isinstance(r6.result, dict)
        bad_blocks = r6.result["content"]
        assert isinstance(bad_blocks, list)
        assert isinstance(bad_blocks[0], dict)
        with pytest.raises(json.JSONDecodeError):
            json.loads(str(bad_blocks[0]["text"]))

        # 7. SchemaDriftFault on tools/list
        c7 = ChaosTransport(
            base,
            ChaosSchedule(
                [
                    FaultRule(
                        SchemaDriftFault(added_required="audit_reason", target_tool="get_ticket"),
                        Always(),
                        method="tools/list",
                    )
                ]
            ),
        )
        r7 = await c7.send_request(JsonRpcRequest(id=8, method="tools/list", params={}))
        assert isinstance(r7, JsonRpcSuccessResponse)
        assert isinstance(r7.result, dict)
        tools_list = r7.result["tools"]
        assert isinstance(tools_list, list)
        gt = next(t for t in tools_list if isinstance(t, dict) and t.get("name") == "get_ticket")
        assert isinstance(gt["inputSchema"], dict)
        assert "audit_reason" in gt["inputSchema"]["required"]  # type: ignore[operator]

        # 8. DropConnectionFault
        c8 = ChaosTransport(base, ChaosSchedule([FaultRule(DropConnectionFault(), Always())]))
        with pytest.raises(ProtocolError, match="disconnect"):
            await c8.send_request(_tool_req(9, "get_ticket", {"ticket_id": "TKT-1"}))
