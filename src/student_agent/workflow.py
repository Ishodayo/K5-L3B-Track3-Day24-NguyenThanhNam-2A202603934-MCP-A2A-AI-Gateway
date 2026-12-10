from __future__ import annotations

import json
from typing import Any

from .resilience import ResilientGateway
from .trace import TraceWriter

# Bước 1 (checkpoint 0:15-0:30): gọi thử 3 tool MCP cho L3A_MOCK_001 và in evidence ra
# để hiểu envelope (evidence_ref, data, found, warnings). Sẽ thay bằng workflow thật ở Bước 2.
PROBE_TOOLS = ("get_order", "get_payments", "get_shipment")


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Implement the L3A coordinator and specialist-agent workflow here."""
    del trace
    cid = case["case_id"]
    order_id = case["referenced_order_ids"][0] if case["referenced_order_ids"] else None
    if cid == "L3A_MOCK_001" and order_id:
        print(f"== {cid}: {case['customer_message']}")
        for tool in PROBE_TOOLS:
            evidence = await gateway.call(tool, case_id=cid, order_id=order_id)
            print(f"-- {tool}")
            print(json.dumps(evidence, indent=2, ensure_ascii=False))
    raise NotImplementedError("Implement the L3A multi-agent workflow in solve_case()")
