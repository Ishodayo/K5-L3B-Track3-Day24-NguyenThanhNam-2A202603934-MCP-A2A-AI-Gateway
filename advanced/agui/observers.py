"""Observing wrappers: turn gateway calls and trace events into AG-UI events, without
changing ``solve_case``."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from ag_ui.core import (
    BaseEvent,
    StateDeltaEvent,
    StepFinishedEvent,
    StepStartedEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)

from student_agent.resilience import GatewayError, ResilientGateway, ToolOutcome
from student_agent.trace import TraceWriter


def _summary(evidence: dict[str, Any]) -> dict[str, Any]:
    """What the browser may see of one piece of evidence: never the customer data itself."""
    data = evidence.get("data") or {}
    return {"evidence_ref": evidence.get("evidence_ref"), "domain": evidence.get("domain"),
            "found": data.get("found", True)}


class ObservingGateway:
    """Same ``call``/``try_call`` interface as ResilientGateway; reports each MCP call."""

    def __init__(self, inner: ResilientGateway, queue: asyncio.Queue[BaseEvent]) -> None:
        self._inner = inner
        self._queue = queue

    @property
    def stats(self):  # noqa: ANN201 - passthrough for the CLI-like summary
        return self._inner.stats

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    def forget_case(self, case_id: str) -> None:
        self._inner.forget_case(case_id)

    async def _observe(self, tool_name: str, case_id: str, arguments: dict[str, str],
                       run) -> Any:  # noqa: ANN001
        call_id = f"call_{uuid.uuid4().hex[:12]}"
        await self._queue.put(ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name))
        await self._queue.put(ToolCallArgsEvent(
            tool_call_id=call_id, delta=json.dumps({"case_id": case_id, **arguments})))
        await self._queue.put(ToolCallEndEvent(tool_call_id=call_id))
        before = self._inner.stats.server_calls
        try:
            result = await run()
        except GatewayError as exc:
            content = {"ok": False, "error_kind": str(exc.kind),
                       "attempts": self._inner.stats.server_calls - before}
            await self._queue.put(ToolCallResultEvent(
                message_id=f"msg_{call_id}", tool_call_id=call_id, content=json.dumps(content)))
            raise
        evidence = result.evidence if isinstance(result, ToolOutcome) else result
        attempts = self._inner.stats.server_calls - before
        if evidence is not None:
            content = {"ok": True, **_summary(evidence), "attempts": attempts}
        else:
            content = {"ok": False, "error_kind": str(result.error_kind), "attempts": attempts}
        await self._queue.put(ToolCallResultEvent(
            message_id=f"msg_{call_id}", tool_call_id=call_id, content=json.dumps(content)))
        return result

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        return await self._observe(tool_name, case_id, arguments,
                                   lambda: self._inner.call(tool_name, case_id=case_id,
                                                            **arguments))

    async def try_call(self, tool_name: str, *, case_id: str, **arguments: str) -> ToolOutcome:
        return await self._observe(tool_name, case_id, arguments,
                                   lambda: self._inner.try_call(tool_name, case_id=case_id,
                                                                **arguments))


class ObservingTrace:
    """Writes the demo trace file, and streams STEP_* and ``add /timeline/-`` deltas."""

    def __init__(self, inner: TraceWriter, queue: asyncio.Queue[BaseEvent]) -> None:
        self._inner = inner
        self._queue = queue
        self.open_steps: list[str] = []

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._inner.emit(**kwargs)
        kind = event["event_type"]
        if kind == "task_assigned" and event.get("target"):
            step = event["target"]
            self.open_steps.append(step)
            self._queue.put_nowait(StepStartedEvent(step_name=step))
        elif kind == "handoff" and event["actor"] in self.open_steps:
            self.open_steps.remove(event["actor"])
            self._queue.put_nowait(StepFinishedEvent(step_name=event["actor"]))
        row = {key: event.get(key) for key in ("occurred_at", "actor", "event_type", "target",
                                               "decision_code", "tool_name")}
        row["evidence_refs"] = event.get("evidence_refs") or []
        self._queue.put_nowait(StateDeltaEvent(delta=[{"op": "add", "path": "/timeline/-",
                                                       "value": row}]))
        return event

    def close_open_steps(self) -> None:
        while self.open_steps:
            self._queue.put_nowait(StepFinishedEvent(step_name=self.open_steps.pop()))
