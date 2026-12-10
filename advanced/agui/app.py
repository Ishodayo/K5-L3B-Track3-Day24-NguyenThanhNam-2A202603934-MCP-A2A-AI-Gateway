"""AG-UI backend (bonus 2): stream a live investigation over SSE, then chat about it.

    day24 mock-server --fault-rate 0.05          # terminal 1
    python -m advanced.agui.app --root . --port 8770  # terminal 2, open http://127.0.0.1:8770

POST /agent takes an AG-UI ``RunAgentInput``. If the last user message (or
``forwardedProps.case_id``) names a case id, the backend runs the student's own ``solve_case``
and streams TOOL_CALL_*, STEP_*, STATE_DELTA and a summary message. Otherwise the message is a
follow-up question answered only from the output already produced in the same ``threadId``.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

import uvicorn
from ag_ui.core import (
    BaseEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
)
from ag_ui.encoder import EventEncoder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, StreamingResponse
from starlette.routing import Route

from student_agent.cases import CASE_ID_PATTERN, load_case_set
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import EvidenceSource, ResilientGateway, RetryPolicy
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

from .chat import answer
from .observers import ObservingGateway, ObservingTrace

CASE_IN_TEXT = re.compile(r"\b([A-Z0-9][A-Z0-9_-]{2,63})\b")
Solver = Callable[..., Awaitable[dict[str, Any]]]
SourceFactory = Callable[[], AbstractAsyncContextManager[EvidenceSource]]
_END = object()


def _leaf(exc: BaseException) -> BaseException:
    """The real error inside task-group wrappers (anyio wraps solver errors)."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def _text_events(text: str) -> list[BaseEvent]:
    message_id = f"msg_{uuid.uuid4().hex[:12]}"
    chunks = [text[i:i + 80] for i in range(0, len(text), 80)] or [" "]
    return ([TextMessageStartEvent(message_id=message_id, role="assistant")]
            + [TextMessageContentEvent(message_id=message_id, delta=chunk) for chunk in chunks]
            + [TextMessageEndEvent(message_id=message_id)])


def summary_text(output: dict[str, Any]) -> str:
    a = output["assessment"]
    return (f"{output['case_id']}: {a['primary_issue']} ({a['case_status']}, confidence "
            f"{a['confidence']}). Hoàn {output['financial_resolution']['recommended_refund_brl']}"
            f" BRL, {len(output['evidence_refs'])} evidence ref.")


class AgentBackend:
    def __init__(self, *, cases: dict[str, dict[str, Any]], source_factory: SourceFactory,
                 trace_path: Path, contracts: Contracts, solver: Solver = solve_case,
                 retry_policy: RetryPolicy | None = None) -> None:
        self.cases = cases
        self.source_factory = source_factory
        self.trace_path = trace_path
        self.contracts = contracts
        self.solver = solver
        self.retry_policy = retry_policy
        self.threads: dict[str, dict[str, Any]] = {}  # threadId -> last output

    @staticmethod
    def _last_user_text(run: RunAgentInput) -> str:
        for message in reversed(run.messages):
            if getattr(message, "role", None) == "user":
                content = message.content
                return content if isinstance(content, str) else ""
        return ""

    def _requested_case(self, run: RunAgentInput, text: str) -> str | None:
        props = run.forwarded_props if isinstance(run.forwarded_props, dict) else {}
        wanted = props.get("case_id")
        if isinstance(wanted, str) and CASE_ID_PATTERN.fullmatch(wanted):
            return wanted
        for token in CASE_IN_TEXT.findall(text):
            if token in self.cases:
                return token
        return None

    async def run(self, run: RunAgentInput) -> AsyncIterator[BaseEvent]:
        yield RunStartedEvent(thread_id=run.thread_id, run_id=run.run_id)
        text = self._last_user_text(run)
        case_id = self._requested_case(run, text)
        if case_id is None:
            output = self.threads.get(run.thread_id)
            for event in _text_events(answer(text, output)):
                yield event
            yield RunFinishedEvent(thread_id=run.thread_id, run_id=run.run_id)
            return
        async for event in self._investigate(run, case_id):
            yield event

    async def _investigate(self, run: RunAgentInput, case_id: str) -> AsyncIterator[BaseEvent]:
        yield StateSnapshotEvent(snapshot={"status": "running", "case_id": case_id,
                                           "timeline": [], "output": None})
        queue: asyncio.Queue[Any] = asyncio.Queue()
        trace = ObservingTrace(TraceWriter(self.trace_path, self.contracts), queue)
        result: dict[str, Any] = {}

        async def work() -> None:
            try:
                async with self.source_factory() as source:
                    gateway = ResilientGateway(source, self.retry_policy)
                    observed = ObservingGateway(gateway, queue)
                    trace.emit(case_id=case_id, event_type="case_received", actor="coordinator")
                    output = await self.solver(self.cases[case_id], observed, trace)
                    self.contracts.validate_output(output, f"agui output {case_id}")
                    trace.emit(case_id=case_id, event_type="case_finalized",
                               actor="coordinator")
                    gateway.forget_case(case_id)
                    result["output"] = output
            except Exception as exc:  # any solver/gateway failure must end as RUN_ERROR
                leaf = _leaf(exc)
                result["error"] = f"{type(leaf).__name__}: {leaf}"
            finally:
                trace.close_open_steps()
                await queue.put(_END)

        task = asyncio.create_task(work())
        try:
            while (event := await queue.get()) is not _END:
                yield event
        finally:
            if not task.done():  # client went away: stop the investigation
                task.cancel()
        if "error" in result:
            yield RunErrorEvent(message=f"Điều tra {case_id} thất bại: {result['error']}",
                                code="SOLVER_ERROR")
            return
        output = result["output"]
        self.threads[run.thread_id] = output
        yield StateDeltaEvent(delta=[{"op": "replace", "path": "/output", "value": output},
                                     {"op": "replace", "path": "/status", "value": "done"}])
        for event in _text_events(summary_text(output)):
            yield event
        yield RunFinishedEvent(thread_id=run.thread_id, run_id=run.run_id)


def build_app(backend: AgentBackend) -> Starlette:
    encoder = EventEncoder()
    page = (Path(__file__).with_name("index.html")).read_text(encoding="utf-8")

    async def index(_: Request) -> HTMLResponse:
        return HTMLResponse(page)

    async def agent(request: Request) -> StreamingResponse:
        run = RunAgentInput.model_validate(await request.json())

        async def stream() -> AsyncIterator[str]:
            async for event in backend.run(run):
                yield encoder.encode(event)

        return StreamingResponse(stream(), media_type=encoder.get_content_type())

    async def cases(_: Request) -> HTMLResponse:
        return HTMLResponse("\n".join(sorted(backend.cases)), media_type="text/plain")

    return Starlette(routes=[Route("/", index), Route("/cases", cases),
                             Route("/agent", agent, methods=["POST"])])


def main() -> None:
    parser = argparse.ArgumentParser(description="AG-UI investigation timeline + chat")
    parser.add_argument("--root", default=".")
    parser.add_argument("--port", type=int, default=8770)
    args = parser.parse_args()
    root = Path(args.root).resolve()
    settings = Settings.load(root)
    contracts = Contracts(root / "contracts" / "schemas")
    case_set = load_case_set(root)
    backend = AgentBackend(
        cases=case_set.cases,
        source_factory=lambda: connect_gateway(settings.mcp_endpoint, settings.team_api_key,
                                               contracts),
        trace_path=root / "traces" / "agui-trace.jsonl",  # never mixed into the graded trace
        contracts=contracts,
    )
    uvicorn.run(build_app(backend), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
