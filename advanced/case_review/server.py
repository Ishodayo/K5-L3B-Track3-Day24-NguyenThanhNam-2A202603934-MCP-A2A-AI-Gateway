"""`case-review` MCP server (bonus 1, MCP Apps).

Read-only view of what the agents produced: it reads ``outputs/<case_id>.json`` and
``traces/trace.jsonl`` and never talks to the Evidence Gateway, so it cannot create or change an
``ev_...`` reference. The only thing it writes is ``review/flags.jsonl`` (operator flags).

Run over stdio for an MCP host:  python -m advanced.case_review.server --root .
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

UI_URI = "ui://case-review/review.html"
REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
UNLINKED = "không liên kết"
HTML_PATH = Path(__file__).with_name("review.html")


class CaseStore:
    """File access for one repository root, with case_id validated before any path is built."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.outputs = self.root / "outputs"
        self.trace_path = self.root / "traces" / "trace.jsonl"
        self.flags_path = self.root / "review" / "flags.jsonl"

    @staticmethod
    def check_case_id(case_id: str) -> str:
        if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
            raise ToolError(f"invalid case_id {case_id!r}")
        return case_id

    def case_ids(self) -> list[str]:
        return sorted(p.stem for p in self.outputs.glob("*.json")
                      if CASE_ID_PATTERN.fullmatch(p.stem))

    def output(self, case_id: str) -> dict[str, Any]:
        path = self.outputs / f"{self.check_case_id(case_id)}.json"
        if not path.is_file():
            raise ToolError(f"no output for {case_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    def events(self, case_id: str) -> list[dict[str, Any]]:
        if not self.trace_path.is_file():
            return []
        events = []
        with self.trace_path.open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    event = json.loads(line)
                    if event.get("case_id") == case_id:
                        events.append(event)
        return events

    def flags(self) -> list[dict[str, Any]]:
        if not self.flags_path.is_file():
            return []
        lines = self.flags_path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def add_flag(self, case_id: str, reason_code: str) -> tuple[dict[str, Any], bool]:
        """Idempotent: the same (case_id, reason_code) is written at most once."""
        self.check_case_id(case_id)
        if not REASON_CODE_PATTERN.fullmatch(reason_code or ""):
            raise ToolError(f"invalid reason_code {reason_code!r}")
        self.output(case_id)  # only cases that have an output can be flagged
        for flag in self.flags():
            if flag["case_id"] == case_id and flag["reason_code"] == reason_code:
                return flag, False
        flag = {"case_id": case_id, "reason_code": reason_code,
                "flagged_at": datetime.now(UTC).isoformat().replace("+00:00", "Z")}
        self.flags_path.parent.mkdir(parents=True, exist_ok=True)
        with self.flags_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(flag, ensure_ascii=False) + "\n")
        return flag, True


def build_review(store: CaseStore, case_id: str) -> dict[str, Any]:
    """Everything the reviewer needs for one case, from outputs/ and traces/ only."""
    output = store.output(case_id)
    events = store.events(case_id)
    consumers: dict[str, list[str]] = {}
    for event in events:
        if event.get("event_type") == "tool_result_consumed":
            for ref in event.get("evidence_refs") or []:
                consumers.setdefault(ref, []).append(
                    f"{event.get('actor')}:{event.get('tool_name') or '?'}")
    evidence = [{"evidence_ref": ref, "consumed_by": consumers.get(ref, [UNLINKED]),
                 "linked": ref in consumers}
                for ref in output.get("evidence_refs", [])]
    finance = output.get("financial_resolution", {})
    flags = [f for f in store.flags() if f["case_id"] == case_id]
    return {
        "case_id": case_id,
        "assessment": output.get("assessment", {}),
        "recommended_refund_brl": finance.get("recommended_refund_brl", 0),
        "refund_lines": finance.get("refund_lines", []),
        "responsible_parties": output.get("root_cause_analysis", {}).get("responsible_parties", []),
        "data_conflicts": output.get("data_conflicts", []),
        "resolution_actions": output.get("resolution_actions", []),
        "timeline": [{"occurred_at": e.get("occurred_at"), "actor": e.get("actor"),
                      "event_type": e.get("event_type"), "target": e.get("target"),
                      "decision_code": e.get("decision_code"), "tool_name": e.get("tool_name")}
                     for e in events],
        "evidence": evidence,
        "unlinked_evidence_refs": [e["evidence_ref"] for e in evidence if not e["linked"]],
        "flags": [f["reason_code"] for f in flags],
    }


def review_text(review: dict[str, Any]) -> str:
    """Plain-text version for hosts without MCP Apps."""
    a = review["assessment"]
    lines = [
        f"{review['case_id']}: {a.get('primary_issue')} / {a.get('case_status')} "
        f"(confidence {a.get('confidence')})",
        f"Refund: {review['recommended_refund_brl']} BRL in {len(review['refund_lines'])} line(s)",
        "Responsible: " + (", ".join(f"{p['party_type']}:{p['party_id']}"
                                     for p in review["responsible_parties"]) or "none"),
        f"Data conflicts: {len(review['data_conflicts'])}",
        f"Trace events: {len(review['timeline'])}",
    ]
    for item in review["evidence"]:
        lines.append(f"  {item['evidence_ref']} <- {', '.join(item['consumed_by'])}")
    if review["unlinked_evidence_refs"]:
        lines.append(f"WARNING: {len(review['unlinked_evidence_refs'])} evidence ref(s) "
                     "have no tool_result_consumed event")
    return "\n".join(lines)


def create_server(root: Path) -> MCPServer:
    store = CaseStore(root)
    apps = Apps()

    @apps.tool(resource_uri=UI_URI, name="review_case",
               description="Show one case's conclusion, refund, trace timeline and evidence "
                           "linkage for human review (read-only).")
    def review_case(case_id: str) -> CallToolResult:
        review = build_review(store, case_id)
        return CallToolResult(content=[TextContent(type="text", text=review_text(review))],
                              structured_content=review)

    @apps.tool(resource_uri=UI_URI, visibility=["app"], name="flag_case",
               description="Mark a case for re-review (called by the review UI only). "
                           "Idempotent per (case_id, reason_code); never edits outputs/.")
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        flag, created = store.add_flag(case_id, reason_code)
        state = "flagged" if created else "already flagged"
        return CallToolResult(
            content=[TextContent(type="text", text=f"{case_id} {state}: {reason_code}")],
            structured_content={**flag, "created": created})

    apps.add_html_resource(UI_URI, HTML_PATH.read_text(encoding="utf-8"),
                           name="case-review", title="Case review",
                           description="Human review screen for one case")

    server = MCPServer("case-review", extensions=[apps])

    @server.tool(name="list_cases", description="Case ids that have an output, with their issue.")
    def list_cases() -> CallToolResult:
        rows = []
        for case_id in store.case_ids():
            a = store.output(case_id).get("assessment", {})
            rows.append({"case_id": case_id, "primary_issue": a.get("primary_issue"),
                         "case_status": a.get("case_status"), "confidence": a.get("confidence")})
        text = "\n".join(f"{r['case_id']} {r['primary_issue']} {r['case_status']}" for r in rows)
        return CallToolResult(content=[TextContent(type="text", text=text or "no outputs")],
                              structured_content={"cases": rows})

    @server.tool(name="list_flagged", description="Cases flagged by a human reviewer.")
    def list_flagged() -> CallToolResult:
        flags = store.flags()
        text = "\n".join(f"{f['case_id']} {f['reason_code']}" for f in flags)
        return CallToolResult(content=[TextContent(type="text", text=text or "no flags")],
                              structured_content={"flags": flags})

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="case-review MCP server (MCP Apps bonus)")
    parser.add_argument("--root", default=".", help="repository root with outputs/ and traces/")
    parser.add_argument("--transport", default="stdio", choices=["stdio", "streamable-http"])
    parser.add_argument("--port", type=int, default=8002)
    args = parser.parse_args()
    server = create_server(Path(args.root))
    if args.transport == "stdio":
        server.run()
    else:
        server.run(transport="streamable-http", port=args.port)


if __name__ == "__main__":
    main()
