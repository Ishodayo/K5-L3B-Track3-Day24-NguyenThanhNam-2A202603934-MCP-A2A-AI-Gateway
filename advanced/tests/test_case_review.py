"""In-process tests for the MCP Apps `case-review` server (bonus 1)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp import Client

from advanced.case_review.server import UI_URI, create_server

LINKED = "ev_MOCK_linkedlinkedlinkedlinked01"
ORPHAN = "ev_MOCK_orphanorphanorphanorphan01"

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "outputs").mkdir()
    (tmp_path / "traces").mkdir()
    output = {
        "schema_version": "day24-l3a-output-v2", "case_id": "L3A_MOCK_001",
        "assessment": {"primary_issue": "canceled_order_paid", "case_status": "action_required",
                       "confidence": 0.9},
        "affected_entities": {"order_ids": ["o1"], "item_ids": [], "seller_ids": [],
                              "payment_references": [], "shipment_ids": []},
        "root_cause_analysis": {"ranked_causes": [{"cause_code": "CANCELED", "rank": 1}],
                                "responsible_parties": [{"party_type": "platform",
                                                         "party_id": None}]},
        "evidence_refs": [LINKED, ORPHAN], "data_conflicts": [],
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 56.47,
                                 "refund_lines": [{"reason_code": "R", "amount_brl": 56.47,
                                                   "entity_id": "o1"}]},
        "resolution_actions": ["REFUND"],
    }
    (tmp_path / "outputs" / "L3A_MOCK_001.json").write_text(json.dumps(output))
    events = [
        {"case_id": "L3A_MOCK_001", "event_type": "case_received", "actor": "coordinator",
         "occurred_at": "2026-12-10T00:00:00Z"},
        {"case_id": "L3A_MOCK_001", "event_type": "tool_result_consumed", "actor": "order-agent",
         "tool_name": "get_order", "evidence_refs": [LINKED],
         "occurred_at": "2026-12-10T00:00:01Z"},
        {"case_id": "L3A_MOCK_002", "event_type": "tool_result_consumed", "actor": "order-agent",
         "tool_name": "get_order", "evidence_refs": [ORPHAN],
         "occurred_at": "2026-12-10T00:00:02Z"},  # another case: must not link
    ]
    (tmp_path / "traces" / "trace.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n")
    return tmp_path


async def test_tools_declare_ui_metadata(root: Path) -> None:
    async with Client(create_server(root)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert {"review_case", "flag_case", "list_cases", "list_flagged"} <= set(tools)
    assert tools["review_case"].meta["ui"]["resourceUri"] == UI_URI
    assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]


async def test_ui_resource_is_mcp_app_html(root: Path) -> None:
    async with Client(create_server(root)) as client:
        result = await client.read_resource(UI_URI)
    content = result.contents[0]
    assert content.mime_type == "text/html;profile=mcp-app"
    assert "ui/initialize" in content.text
    assert "innerHTML" not in content.text  # data is rendered with textContent only


async def test_review_case_flags_unlinked_evidence(root: Path) -> None:
    async with Client(create_server(root)) as client:
        result = await client.call_tool("review_case", {"case_id": "L3A_MOCK_001"})
    data = result.structured_content
    assert not result.is_error
    assert data["unlinked_evidence_refs"] == [ORPHAN]
    linked = {e["evidence_ref"]: e["consumed_by"] for e in data["evidence"]}
    assert linked[LINKED] == ["order-agent:get_order"]
    assert linked[ORPHAN] == ["không liên kết"]
    assert [e["event_type"] for e in data["timeline"]] == ["case_received",
                                                           "tool_result_consumed"]
    assert "WARNING" in result.content[0].text  # text fallback for hosts without Apps


@pytest.mark.parametrize("bad", ["../secrets", "..\\secrets", "l3a_mock_001", "A", ""])
async def test_path_traversal_case_id_is_rejected(root: Path, bad: str) -> None:
    async with Client(create_server(root)) as client:
        result = await client.call_tool("review_case", {"case_id": bad})
    assert result.is_error


async def test_flag_case_is_idempotent_and_never_touches_outputs(root: Path) -> None:
    before = (root / "outputs" / "L3A_MOCK_001.json").read_bytes()
    async with Client(create_server(root)) as client:
        first = await client.call_tool("flag_case", {"case_id": "L3A_MOCK_001",
                                                     "reason_code": "NEEDS_SECOND_REVIEW"})
        second = await client.call_tool("flag_case", {"case_id": "L3A_MOCK_001",
                                                      "reason_code": "NEEDS_SECOND_REVIEW"})
        bad = await client.call_tool("flag_case", {"case_id": "L3A_MOCK_001",
                                                   "reason_code": "bad code"})
        flagged = await client.call_tool("list_flagged", {})
    assert first.structured_content["created"] is True
    assert second.structured_content["created"] is False
    assert bad.is_error
    lines = (root / "review" / "flags.jsonl").read_text().splitlines()
    assert len(lines) == 1
    assert [f["case_id"] for f in flagged.structured_content["flags"]] == ["L3A_MOCK_001"]
    assert (root / "outputs" / "L3A_MOCK_001.json").read_bytes() == before


async def test_list_cases(root: Path) -> None:
    async with Client(create_server(root)) as client:
        result = await client.call_tool("list_cases", {})
    assert result.structured_content["cases"][0]["primary_issue"] == "canceled_order_paid"
