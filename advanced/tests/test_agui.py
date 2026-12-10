"""AG-UI bonus tests: event ordering, state reconstruction, follow-up chat, RUN_ERROR.

The investigation runs the real ``solve_case`` against the real mock Evidence Gateway
(``evidence_mock``), in process, over a tiny synthetic world.
"""

from __future__ import annotations

import copy
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from ag_ui.core import RunAgentInput
from mcp import Client

from advanced.agui.app import AgentBackend
from evidence_mock.server import EvidenceService, build_server
from evidence_mock.world import WORLD_VERSION, World
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import EvidenceGateway
from student_agent.resilience import RetryPolicy

ROOT = Path(__file__).resolve().parents[2]
CASE_ID = "CASE_A"
REQUIRED = {"case_received", "task_assigned", "handoff", "verification_completed",
            "case_finalized"}

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def world() -> dict[str, Any]:
    return {
        "world_version": WORLD_VERSION,
        "orders": {"o1": {"order_id": "o1", "customer_id": "c1", "order_status": "canceled",
                          "order_delivered_customer_date": None,
                          "order_estimated_delivery_date": "2018-01-10 00:00:00"}},
        "items": {"o1": [{"item_id": "o1#1", "product_id": "p1", "seller_id": "s1",
                          "shipping_limit_date": "2018-01-02 10:00:00",
                          "price": 10.0, "freight_value": 2.0}]},
        "payments": {"o1": [{"payment_reference": "pay1", "authorization_id": "a1",
                             "payment_sequential": 1, "payment_value": 12.0,
                             "status": "captured"}]},
        "shipments": {}, "refunds": {}, "sellers": {}, "customers": {}, "products": {},
        "policies": {"refund": {"canceled_or_unavailable_after_payment": "Refund the full "
                                "amount captured for the order."}},
        "case_scopes": {CASE_ID: {"order_ids": ["o1"]}},
    }


CASE = {"case_id": CASE_ID, "channel": "chat", "received_at": "2018-01-05T00:00:00Z",
        "customer_id": "c1", "referenced_order_ids": ["o1"],
        "customer_message": "My order o1 was canceled but I was still charged R$ 12.00."}


def make_backend(tmp_path: Path, solver=None, fault_rate: float = 0.0) -> AgentBackend:  # noqa: ANN001
    contracts = Contracts(ROOT / "contracts" / "schemas")
    service = EvidenceService(World(world()), tmp_path / "audit.jsonl", fault_rate=fault_rate,
                              seed=7)

    @asynccontextmanager
    async def source() -> AsyncIterator[EvidenceGateway]:
        async with Client(build_server(service)) as client:
            yield EvidenceGateway(client.session, contracts)

    kwargs = {"solver": solver} if solver else {}
    return AgentBackend(cases={CASE_ID: CASE}, source_factory=source,
                        trace_path=tmp_path / "agui-trace.jsonl", contracts=contracts,
                        retry_policy=RetryPolicy(base_delay=0.0, max_delay=0.0, jitter=0.0),
                        **kwargs)


def run_input(thread: str, text: str, run: str = "r1") -> RunAgentInput:
    return RunAgentInput.model_validate({
        "threadId": thread, "runId": run, "state": {}, "tools": [], "context": [],
        "forwardedProps": {}, "messages": [{"id": f"u_{run}", "role": "user", "content": text}],
    })


async def collect(backend: AgentBackend, run: RunAgentInput) -> list[dict[str, Any]]:
    return [event.model_dump(mode="json", by_alias=True, exclude_none=True)
            async for event in backend.run(run)]


def check_ordering(events: list[dict[str, Any]]) -> None:
    types = [e["type"] for e in events]
    assert types[0] == "RUN_STARTED"
    terminal = [i for i, t in enumerate(types) if t in ("RUN_FINISHED", "RUN_ERROR")]
    assert terminal == [len(types) - 1], "exactly one terminal event, and it is the last one"
    messages: dict[str, list[str]] = {}
    tools: dict[str, list[str]] = {}
    open_steps: list[str] = []
    for e in events:
        t = e["type"]
        if t.startswith("TEXT_MESSAGE_"):
            messages.setdefault(e["messageId"], []).append(t)
        elif t.startswith("TOOL_CALL_"):
            tools.setdefault(e["toolCallId"], []).append(t)
        elif t == "STEP_STARTED":
            open_steps.append(e["stepName"])
        elif t == "STEP_FINISHED":
            assert e["stepName"] in open_steps
            open_steps.remove(e["stepName"])
    assert not open_steps
    for seq in messages.values():
        assert seq[0] == "TEXT_MESSAGE_START" and seq[-1] == "TEXT_MESSAGE_END"
        assert set(seq[1:-1]) == {"TEXT_MESSAGE_CONTENT"}
    for seq in tools.values():
        assert seq == ["TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"]


def apply_patch(doc: dict[str, Any], ops: list[dict[str, Any]]) -> None:
    for op in ops:
        *parents, last = op["path"].split("/")[1:]
        target = doc
        for part in parents:
            target = target[part]
        if op["op"] == "add" and isinstance(target, list):
            target.append(op["value"]) if last == "-" else target.insert(int(last), op["value"])
        elif op["op"] in ("add", "replace"):
            target[last] = op["value"]
        else:
            raise AssertionError(f"unexpected op {op}")


async def test_investigation_follows_ordering_rules(tmp_path: Path) -> None:
    events = await collect(make_backend(tmp_path), run_input("t1", "Điều tra CASE_A"))
    check_ordering(events)
    assert events[-1]["type"] == "RUN_FINISHED"
    results = [json.loads(e["content"]) for e in events if e["type"] == "TOOL_CALL_RESULT"]
    assert results and all(set(r) <= {"ok", "evidence_ref", "domain", "found", "attempts",
                                      "error_kind"} for r in results)  # summary only, no data
    assert (tmp_path / "agui-trace.jsonl").is_file()  # separate demo trace


async def test_snapshot_plus_deltas_rebuild_final_state(tmp_path: Path) -> None:
    events = await collect(make_backend(tmp_path), run_input("t1", "CASE_A"))
    state: dict[str, Any] = {}
    for e in events:
        if e["type"] == "STATE_SNAPSHOT":
            state = copy.deepcopy(e["snapshot"])
        elif e["type"] == "STATE_DELTA":
            apply_patch(state, e["delta"])
    assert state["status"] == "done"
    assert state["output"]["case_id"] == CASE_ID
    assert state["output"]["assessment"]["primary_issue"] == "canceled_order_paid"
    assert {row["event_type"] for row in state["timeline"]} >= REQUIRED


async def test_follow_up_question_uses_thread_output(tmp_path: Path) -> None:
    backend = make_backend(tmp_path)
    await collect(backend, run_input("t1", "CASE_A"))
    events = await collect(backend, run_input("t1", "hoàn bao nhiêu?", run="r2"))
    check_ordering(events)
    text = "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert "12.0 BRL" in text
    other = await collect(backend, run_input("t2", "hoàn bao nhiêu?", run="r3"))
    other_text = "".join(e["delta"] for e in other if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert "Chưa có kết quả" in other_text  # threads do not share outputs


async def test_solver_error_ends_with_run_error(tmp_path: Path) -> None:
    async def broken(case, gateway, trace):  # noqa: ANN001, ANN202
        await gateway.try_call("get_order", case_id=case["case_id"], order_id="o1")
        raise NotImplementedError("Implement the L3A multi-agent workflow in solve_case()")

    events = await collect(make_backend(tmp_path, solver=broken), run_input("t1", "CASE_A"))
    check_ordering(events)
    assert events[-1]["type"] == "RUN_ERROR"
    assert "NotImplementedError" in events[-1]["message"]


async def test_retries_are_visible_and_run_still_finishes(tmp_path: Path) -> None:
    events = await collect(make_backend(tmp_path, fault_rate=0.4), run_input("t1", "CASE_A"))
    check_ordering(events)
    attempts = [json.loads(e["content"]).get("attempts", 1)
                for e in events if e["type"] == "TOOL_CALL_RESULT"]
    assert max(attempts) > 1  # at least one tool call was retried and the UI can show it
