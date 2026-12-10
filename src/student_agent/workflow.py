"""L3A multi-agent workflow: coordinator + specialist agents over the MCP Evidence Gateway.

Every conclusion is derived from evidence returned by ``gateway`` (never from the customer's
words alone) and every cited ``evidence_ref`` is one the server issued for this case.

Agents (each one only calls the tools of its own domain):
- coordinator    : reads the complaint, assigns tasks, assembles the output (no tool calls)
- order-agent    : get_order, get_order_items
- payment-agent  : get_payments
- shipment-agent : get_shipment
- refund-agent   : get_refunds
- policy-agent   : get_policy(topic)
- verifier       : no tool calls; cross-checks the draft output before it is final
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

COORDINATOR = "coordinator"
ORDER_AGENT = "order-agent"
PAYMENT_AGENT = "payment-agent"
SHIPMENT_AGENT = "shipment-agent"
REFUND_AGENT = "refund-agent"
POLICY_AGENT = "policy-agent"
VERIFIER = "verifier"

HIGH_CONFIDENCE = 0.9
LOW_CONFIDENCE = 0.3
MONEY_TOLERANCE = 0.01

# Keyword rules that turn the complaint into a first hint for routing. The hint only decides
# which agents are asked; the final primary_issue always comes from evidence.
HINT_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("refund", ("refund for canceled", "haven't received my refund", "where is the refund")),
    ("unavailable", ("out of stock", "unavailable")),
    ("canceled", ("canceled", "cancelled")),
    ("payment", ("charged twice", "same charge", "double charge", "more than one charge",
                 "charged more", "does not match", "payment of my order")),
    ("late", ("late", "after the promised date")),
    ("not_received", ("never received",)),
)


def complaint_hint(message: str) -> str:
    text = message.lower()
    for hint, keywords in HINT_RULES:
        if any(keyword in text for keyword in keywords):
            return hint
    return "unknown"


def money(value: float) -> float:
    return round(float(value) + 0.0, 2)


def parse_time(value: str | None) -> datetime | None:
    """Server timestamps look like ``2018-07-31 15:02:00``; case inputs use ISO ``...Z``."""
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "").replace("T", " "))


@dataclass
class CaseContext:
    """Shared blackboard of one case: evidence each agent received and the trace helpers."""

    case: dict[str, Any]
    gateway: ResilientGateway
    trace: TraceWriter
    evidence: dict[str, dict[str, Any]] = field(default_factory=dict)  # tool key -> evidence
    failed_tools: list[str] = field(default_factory=list)

    @property
    def case_id(self) -> str:
        return self.case["case_id"]

    def assign(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.case_id, event_type="task_assigned", actor=COORDINATOR,
                        target=agent, decision_code=code)

    def handoff(self, agent: str, code: str, refs: list[str] | None = None) -> None:
        self.trace.emit(case_id=self.case_id, event_type="handoff", actor=agent,
                        target=COORDINATOR, decision_code=code, evidence_refs=refs or None)

    async def fetch(self, agent: str, tool: str, key: str | None = None,
                    **arguments: str) -> dict[str, Any] | None:
        """Call one tool through the resilient gateway; ``None`` if it stayed unreachable."""
        outcome = await self.gateway.try_call(tool, case_id=self.case_id, **arguments)
        if not outcome.ok or outcome.evidence is None:
            self.failed_tools.append(tool)
            return None
        evidence = outcome.evidence
        self.evidence[key or tool] = evidence
        self.trace.emit(case_id=self.case_id, event_type="tool_result_consumed", actor=agent,
                        tool_name=tool, evidence_refs=[evidence["evidence_ref"]])
        return evidence

    def ref(self, key: str) -> str | None:
        evidence = self.evidence.get(key)
        return evidence["evidence_ref"] if evidence else None


@dataclass
class Finding:
    """What the coordinator assembles before the verifier checks it."""

    primary_issue: str
    case_status: str
    confidence: float
    cause_code: str
    parties: list[dict[str, Any]] = field(default_factory=list)
    refund_lines: list[dict[str, Any]] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    cite: list[str] = field(default_factory=list)  # evidence keys that support the conclusion
    payment_references: list[str] = field(default_factory=list)
    shipment_ids: list[str] = field(default_factory=list)
    data_conflicts: list[dict[str, Any]] = field(default_factory=list)


# --------------------------------------------------------------------------- specialist agents


async def order_agent(ctx: CaseContext, order_id: str) -> dict[str, Any] | None:
    """Looks up the order and its items. Returns a summary for the coordinator."""
    ctx.assign(ORDER_AGENT, "LOOKUP_ORDER")
    order = await ctx.fetch(ORDER_AGENT, "get_order", order_id=order_id)
    if order is None:
        ctx.handoff(ORDER_AGENT, "ORDER_UNREACHABLE")
        return None
    if not order["data"].get("found", True):
        ctx.handoff(ORDER_AGENT, "ORDER_NOT_FOUND", [order["evidence_ref"]])
        return {"found": False}
    items_ev = await ctx.fetch(ORDER_AGENT, "get_order_items", order_id=order_id)
    items = items_ev["data"].get("items", []) if items_ev else []
    summary = {
        "found": True,
        "status": order["data"].get("order_status"),
        "record": order["data"],
        "items": items,
        "items_known": items_ev is not None,
        "goods_total": money(sum(i["price"] + i["freight_value"] for i in items)),
        "freight_total": money(sum(i["freight_value"] for i in items)),
        "seller_ids": sorted({i["seller_id"] for i in items if i.get("seller_id")}),
    }
    refs = [r for r in (ctx.ref("get_order"), ctx.ref("get_order_items")) if r]
    ctx.handoff(ORDER_AGENT, f"ORDER_{str(summary['status']).upper()}", refs)
    return summary


async def payment_agent(ctx: CaseContext, order_id: str, goods_total: float | None) -> dict | None:
    """Reads captures and classifies them: duplicate, overcharge, split or single."""
    ctx.assign(PAYMENT_AGENT, "CHECK_PAYMENTS")
    payments_ev = await ctx.fetch(PAYMENT_AGENT, "get_payments", order_id=order_id)
    if payments_ev is None:
        ctx.handoff(PAYMENT_AGENT, "PAYMENTS_UNREACHABLE")
        return None
    captures = [p for p in payments_ev["data"].get("payments", []) if p.get("status") == "captured"]
    captured_total = money(sum(p["payment_value"] for p in captures))

    duplicates: list[dict[str, Any]] = []
    seen: dict[tuple[str, float], dict[str, Any]] = {}
    for capture in sorted(captures, key=lambda p: p.get("payment_sequential", 0)):
        key = (capture.get("authorization_id"), money(capture["payment_value"]))
        if key in seen:
            duplicates.append(capture)  # the later capture of the same authorization + amount
        else:
            seen[key] = capture

    if duplicates:
        pattern = "DUPLICATE_CAPTURE"
    elif goods_total is not None and captured_total - goods_total > MONEY_TOLERANCE:
        pattern = "OVERCHARGE"
    elif len(captures) > 1:
        pattern = "SPLIT_MATCHES_TOTAL" if goods_total is not None and abs(
            captured_total - goods_total) <= MONEY_TOLERANCE else "SPLIT_UNMATCHED"
    else:
        pattern = "SINGLE_CAPTURE"
    ctx.handoff(PAYMENT_AGENT, pattern, [payments_ev["evidence_ref"]])
    return {
        "captures": captures,
        "captured_total": captured_total,
        "duplicates": duplicates,
        "pattern": pattern,
    }


async def shipment_agent(ctx: CaseContext, order_id: str) -> dict[str, Any] | None:
    """Carrier view of the delivery: hand-over time, delivered date, carrier."""
    ctx.assign(SHIPMENT_AGENT, "CHECK_SHIPMENT")
    shipment = await ctx.fetch(SHIPMENT_AGENT, "get_shipment", order_id=order_id)
    if shipment is None:
        ctx.handoff(SHIPMENT_AGENT, "SHIPMENT_UNREACHABLE")
        return None
    data = shipment["data"]
    code = "SHIPMENT_FOUND" if data.get("found", True) else "SHIPMENT_NOT_FOUND"
    ctx.handoff(SHIPMENT_AGENT, code, [shipment["evidence_ref"]])
    return data


async def refund_agent(ctx: CaseContext, order_id: str) -> dict[str, Any] | None:
    """Existing refunds of the order and where each one stands against its SLA."""
    ctx.assign(REFUND_AGENT, "CHECK_REFUNDS")
    refunds_ev = await ctx.fetch(REFUND_AGENT, "get_refunds", order_id=order_id)
    if refunds_ev is None:
        ctx.handoff(REFUND_AGENT, "REFUNDS_UNREACHABLE")
        return None
    refunds = refunds_ev["data"].get("refunds", [])
    received = parse_time(ctx.case.get("received_at"))
    failed = [r for r in refunds if r.get("status") == "failed"]
    pending = [r for r in refunds if r.get("status") == "pending"]
    within_sla = [r for r in pending
                  if received is None or received <= parse_time(r.get("expected_by"))]
    if failed:
        code = "REFUND_FAILED"
    elif within_sla:
        code = "REFUND_PENDING_WITHIN_SLA"
    elif pending:
        code = "REFUND_PENDING_PAST_SLA"
    else:
        code = "NO_REFUND"
    ctx.handoff(REFUND_AGENT, code, [refunds_ev["evidence_ref"]])
    return {"code": code, "failed": failed, "pending": pending}


async def policy_agent(ctx: CaseContext, topic: str) -> dict[str, Any] | None:
    ctx.assign(POLICY_AGENT, f"POLICY_{topic.upper()}")
    policy = await ctx.fetch(POLICY_AGENT, "get_policy", key=f"policy:{topic}", topic=topic)
    if policy is None:
        ctx.handoff(POLICY_AGENT, "POLICY_UNREACHABLE")
        return None
    ctx.trace.emit(case_id=ctx.case_id, event_type="policy_decided", actor=POLICY_AGENT,
                   decision_code=f"APPLY_{topic.upper()}", evidence_refs=[policy["evidence_ref"]])
    ctx.handoff(POLICY_AGENT, f"POLICY_{topic.upper()}_OK", [policy["evidence_ref"]])
    return policy["data"]


# --------------------------------------------------------------------------- business rules


def degraded(cause: str, cite: list[str]) -> Finding:
    """Not enough evidence to conclude: never guess, refund nothing, ask a human."""
    return Finding("insufficient_evidence", "needs_investigation", LOW_CONFIDENCE, cause,
                   parties=[{"party_type": "unknown", "party_id": None}],
                   actions=["ESCALATE_TO_MANUAL_REVIEW"], cite=cite)


async def resolve_payment_issue(ctx: CaseContext, order_id: str, order: dict) -> Finding:
    """canceled/unavailable paid orders and the three multi-capture patterns."""
    status = order["status"]
    goods_total = order["goods_total"] if order["items_known"] and order["items"] else None
    payments = await payment_agent(ctx, order_id, goods_total)
    if payments is None:
        return degraded("PAYMENT_SOURCE_UNAVAILABLE", ["get_order", "get_order_items"])

    if status in ("canceled", "unavailable") and payments["captured_total"] > 0:
        policy = await policy_agent(ctx, "refund")
        if policy is None:
            return degraded("POLICY_UNAVAILABLE", ["get_order", "get_payments"])
        amount = payments["captured_total"]  # policy: refund the full amount captured
        if status == "canceled":
            issue, cause, reason = ("canceled_order_paid", "CANCELED_ORDER_CAPTURED",
                                    "CANCELED_ORDER_REFUND")
            parties = [{"party_type": "platform", "party_id": None}]
            cite = ["get_order", "get_payments", "policy:refund"]
        else:
            issue, cause, reason = ("unavailable_order_paid", "ITEM_UNAVAILABLE_CAPTURED",
                                    "UNAVAILABLE_ORDER_REFUND")
            sellers = order["seller_ids"]
            parties = ([{"party_type": "seller", "party_id": s} for s in sellers]
                       or [{"party_type": "platform", "party_id": None}])
            cite = ["get_order", "get_order_items", "get_payments", "policy:refund"]
        return Finding(issue, "action_required", HIGH_CONFIDENCE, cause, parties=parties,
                       refund_lines=[{"reason_code": reason, "amount_brl": amount,
                                      "entity_id": order_id}],
                       actions=["REFUND_FULL_CAPTURED_AMOUNT", "NOTIFY_CUSTOMER"], cite=cite,
                       payment_references=[p["payment_reference"] for p in payments["captures"]])

    pattern = payments["pattern"]
    if pattern in ("SINGLE_CAPTURE", "SPLIT_UNMATCHED") and goods_total is None:
        return degraded("ORDER_TOTAL_UNKNOWN", ["get_order", "get_payments"])
    policy = await policy_agent(ctx, "payments")
    if policy is None:
        return degraded("POLICY_UNAVAILABLE", ["get_order", "get_payments"])
    cite = ["get_order", "get_order_items", "get_payments", "policy:payments"]
    all_refs = [p["payment_reference"] for p in payments["captures"]]

    if pattern == "DUPLICATE_CAPTURE":
        lines = [{"reason_code": "DUPLICATE_CAPTURE_REFUND",
                  "amount_brl": money(p["payment_value"]),
                  "entity_id": p["payment_reference"]} for p in payments["duplicates"]]
        return Finding("duplicate_charge", "action_required", HIGH_CONFIDENCE, "DUPLICATE_CAPTURE",
                       parties=[{"party_type": "payment_provider", "party_id": None}],
                       refund_lines=lines, actions=["REFUND_DUPLICATE_CAPTURE", "NOTIFY_CUSTOMER"],
                       cite=cite, payment_references=all_refs)
    if pattern == "OVERCHARGE":
        excess = money(payments["captured_total"] - goods_total)
        entity = all_refs[-1] if len(all_refs) == 1 else order_id
        return Finding("payment_mismatch", "action_required", HIGH_CONFIDENCE,
                       "CAPTURE_ABOVE_ORDER_TOTAL",
                       parties=[{"party_type": "platform", "party_id": None}],
                       refund_lines=[{"reason_code": "OVERCHARGE_REFUND", "amount_brl": excess,
                                      "entity_id": entity}],
                       actions=["REFUND_OVERCHARGE_DIFFERENCE", "NOTIFY_CUSTOMER"],
                       cite=cite, payment_references=all_refs)
    if pattern == "SPLIT_MATCHES_TOTAL":
        return Finding("valid_split_payment", "no_action", HIGH_CONFIDENCE, "VALID_SPLIT_PAYMENT",
                       actions=["EXPLAIN_SPLIT_PAYMENT_TO_CUSTOMER"], cite=cite,
                       payment_references=all_refs)
    # One capture equal to the order total: the evidence contradicts a payment complaint.
    return Finding("unsupported_claim", "no_action", HIGH_CONFIDENCE, "PAYMENT_MATCHES_ORDER_TOTAL",
                   actions=["EXPLAIN_PAYMENT_TO_CUSTOMER"], cite=cite, payment_references=all_refs)


async def resolve_refund_issue(ctx: CaseContext, order_id: str, refunds: dict) -> Finding:
    """A refund already exists: pending inside the SLA, or failed at the payment provider."""
    policy = await policy_agent(ctx, "refund_sla")
    if policy is None:
        return degraded("POLICY_UNAVAILABLE", ["get_order", "get_refunds"])
    cite = ["get_order", "get_refunds", "policy:refund_sla"]
    code = refunds["code"]
    if code == "REFUND_FAILED":
        lines = [{"reason_code": "REISSUE_FAILED_REFUND", "amount_brl": money(r["amount"]),
                  "entity_id": r["refund_id"]} for r in refunds["failed"]]
        return Finding("refund_failed", "action_required", HIGH_CONFIDENCE,
                       "REFUND_FAILED_AT_PROVIDER",
                       parties=[{"party_type": "payment_provider", "party_id": None}],
                       refund_lines=lines, actions=["REISSUE_REFUND", "NOTIFY_CUSTOMER"],
                       cite=cite,
                       payment_references=sorted({r["payment_reference"] for r in refunds["failed"]
                                                  if r.get("payment_reference")}))
    if code == "REFUND_PENDING_WITHIN_SLA":
        return Finding("refund_pending", "no_action", HIGH_CONFIDENCE, "REFUND_WITHIN_SLA",
                       actions=["INFORM_CUSTOMER_EXPECTED_REFUND_DATE"], cite=cite,
                       payment_references=sorted({r["payment_reference"] for r in refunds["pending"]
                                                  if r.get("payment_reference")}))
    # Pending past its expected date: the policy has no rule for it, so do not guess.
    return degraded("REFUND_PENDING_PAST_SLA", cite)


async def resolve_delivery_issue(ctx: CaseContext, order_id: str, order: dict,
                                 hint: str) -> Finding:
    """Late delivery (seller vs logistics), or a delivery claim the evidence contradicts."""
    shipment = await shipment_agent(ctx, order_id)
    if shipment is None:
        return degraded("SHIPMENT_SOURCE_UNAVAILABLE", ["get_order"])
    record = order["record"]
    conflicts: list[dict[str, Any]] = []
    cite = ["get_order", "get_shipment"]

    order_delivered = parse_time(record.get("order_delivered_customer_date"))
    carrier_delivered = parse_time(shipment.get("delivered_at"))
    delivered = carrier_delivered or order_delivered
    if (order_delivered and carrier_delivered
            and order_delivered.date() != carrier_delivered.date()):
        sources = await policy_agent(ctx, "data_sources")
        if sources is None:
            return degraded("DATA_SOURCE_POLICY_UNAVAILABLE", cite)
        # Policy: carrier tracking (shipment) is authoritative over the order record.
        delivered = carrier_delivered
        conflicts.append({
            "field": "delivered_at",
            "sources": ["order.order_delivered_customer_date", "shipment.delivered_at"],
            "selected_source": "shipment.delivered_at",
            "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE",
        })
        cite.append("policy:data_sources")

    estimated = parse_time(shipment.get("estimated_delivery_date")
                           or record.get("order_estimated_delivery_date"))
    shipment_ids = [shipment["shipment_id"]] if shipment.get("shipment_id") else []
    if delivered is None or estimated is None:
        if hint == "not_received" and shipment.get("found", True) is False:
            return degraded("NO_DELIVERY_RECORD", cite)
        return degraded("DELIVERY_DATES_MISSING", cite)

    policy = await policy_agent(ctx, "late_delivery")
    if policy is None:
        return degraded("POLICY_UNAVAILABLE", cite)
    cite.append("policy:late_delivery")

    # Late is decided on calendar days only.
    if delivered.date() <= estimated.date():
        return Finding("unsupported_claim", "no_action", HIGH_CONFIDENCE,
                       "DELIVERED_ON_TIME" if hint != "not_received" else "DELIVERY_CONFIRMED",
                       actions=["EXPLAIN_DELIVERY_RECORD_TO_CUSTOMER"], cite=cite,
                       shipment_ids=shipment_ids, data_conflicts=conflicts)

    cite.insert(1, "get_order_items")
    handed = parse_time(shipment.get("handed_to_carrier_at")
                        or record.get("order_delivered_carrier_date"))
    limits = [parse_time(i.get("shipping_limit_date")) for i in order["items"]]
    limits = [t for t in limits if t is not None]
    if handed is None or not limits:
        return degraded("HANDOVER_TIME_UNKNOWN", cite)
    freight = order["freight_total"]
    line = [{"reason_code": "LATE_DELIVERY_FREIGHT_REFUND", "amount_brl": freight,
             "entity_id": order_id}]
    # Hand-over is compared with date AND time against the latest shipping_limit_date.
    if handed > max(limits):
        parties = [{"party_type": "seller", "party_id": sid} for sid in order["seller_ids"]]
        return Finding("late_delivery_seller", "action_required", HIGH_CONFIDENCE,
                       "SELLER_LATE_HANDOVER", parties=parties, refund_lines=line,
                       actions=["REFUND_FREIGHT", "NOTIFY_CUSTOMER"], cite=cite,
                       shipment_ids=shipment_ids, data_conflicts=conflicts)
    return Finding("late_delivery_logistics", "action_required", HIGH_CONFIDENCE,
                   "CARRIER_LATE_DELIVERY",
                   parties=[{"party_type": "logistics_provider",
                             "party_id": shipment.get("carrier_id")}],
                   refund_lines=line, actions=["REFUND_FREIGHT", "NOTIFY_CUSTOMER"], cite=cite,
                   shipment_ids=shipment_ids, data_conflicts=conflicts)


# --------------------------------------------------------------------------- verifier


def verify(ctx: CaseContext, order_id: str | None, order: dict | None,
           finding: Finding) -> tuple[Finding, str]:
    """Cross-check the draft; on any failed invariant downgrade instead of patching it."""
    problems: list[str] = []
    lines = finding.refund_lines
    total = money(sum(line["amount_brl"] for line in lines))
    if any(line["amount_brl"] < 0 for line in lines):
        problems.append("NEGATIVE_REFUND")
    if finding.case_status == "no_action" and total > 0:
        problems.append("NO_ACTION_WITH_REFUND")
    if finding.case_status == "action_required" and not finding.actions:
        problems.append("ACTION_REQUIRED_WITHOUT_ACTION")
    if finding.case_status == "action_required" and lines and total <= 0:
        problems.append("ZERO_REFUND_LINES")
    missing = [key for key in finding.cite if key not in ctx.evidence]
    if missing or not finding.cite and finding.primary_issue != "insufficient_evidence":
        problems.append("CITED_EVIDENCE_MISSING")
    if finding.primary_issue == "insufficient_evidence" and (total > 0
                                                             or finding.confidence > 0.5):
        problems.append("INSUFFICIENT_BUT_CONFIDENT")
    if not 0 <= finding.confidence <= 1:
        problems.append("CONFIDENCE_OUT_OF_RANGE")
    # Every entity named in the output must come from the evidence of this case.
    known_payments = {p["payment_reference"] for p in
                      ctx.evidence.get("get_payments", {}).get("data", {}).get("payments", [])}
    known_payments |= {r.get("payment_reference") for r in
                       ctx.evidence.get("get_refunds", {}).get("data", {}).get("refunds", [])}
    if any(ref not in known_payments for ref in finding.payment_references):
        problems.append("UNKNOWN_PAYMENT_REFERENCE")
    known_entities = known_payments | {order_id} | {
        r.get("refund_id") for r in
        ctx.evidence.get("get_refunds", {}).get("data", {}).get("refunds", [])}
    if any(line["entity_id"] not in known_entities for line in lines):
        problems.append("UNKNOWN_REFUND_ENTITY")
    sellers = set(order["seller_ids"]) if order and order.get("found") else set()
    if any(p["party_type"] == "seller" and p["party_id"] not in sellers
           for p in finding.parties):
        problems.append("SELLER_NOT_IN_EVIDENCE")

    if not problems:
        return finding, "PASS"
    code = "DOWNGRADED_" + problems[0]
    return degraded(code, [key for key in finding.cite if key in ctx.evidence]), code


# --------------------------------------------------------------------------- assembly


def build_output(ctx: CaseContext, order_id: str | None, order: dict | None,
                 finding: Finding) -> dict[str, Any]:
    refs = [ctx.ref(key) for key in finding.cite]
    refs = list(dict.fromkeys(r for r in refs if r))
    total = money(sum(line["amount_brl"] for line in finding.refund_lines))
    found = bool(order and order.get("found"))
    items = order["items"] if found else []
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": ctx.case_id,
        "assessment": {
            "primary_issue": finding.primary_issue,
            "case_status": finding.case_status,
            "confidence": finding.confidence,
        },
        "affected_entities": {
            "order_ids": [order_id] if order_id and found else [],
            "item_ids": [i["item_id"] for i in items],
            "seller_ids": order["seller_ids"] if found else [],
            "payment_references": finding.payment_references,
            "shipment_ids": finding.shipment_ids,
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": finding.cause_code, "rank": 1}],
            "responsible_parties": finding.parties,
        },
        "evidence_refs": refs,
        "data_conflicts": finding.data_conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": total,
            "refund_lines": finding.refund_lines,
        },
        "resolution_actions": finding.actions,
    }


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Coordinator: route the complaint to specialist agents, then assemble the output."""
    ctx = CaseContext(case, gateway, trace)
    order_ids = case.get("referenced_order_ids") or []
    order_id = order_ids[0] if order_ids else None
    hint = complaint_hint(case.get("customer_message", ""))

    if order_id is None:
        finding = degraded("NO_ORDER_REFERENCED", [])
        return build_output(ctx, None, None, finding)

    order = await order_agent(ctx, order_id)
    if order is None:
        finding = degraded("ORDER_SOURCE_UNAVAILABLE", [])
    elif not order["found"]:
        finding = degraded("ORDER_NOT_FOUND", ["get_order"])
    else:
        finding = await route(ctx, order_id, order, hint)

    finding, verdict = verify(ctx, order_id, order, finding)
    output = build_output(ctx, order_id, order, finding)
    trace.emit(case_id=ctx.case_id, event_type="verification_completed", actor=VERIFIER,
               decision_code=verdict, evidence_refs=output["evidence_refs"][:20] or None)
    return output


async def route(ctx: CaseContext, order_id: str, order: dict, hint: str) -> Finding:
    """Coordinator routing: the complaint hint plus the order status pick the specialists."""
    status = order["status"]
    if hint == "refund" or status == "canceled":
        refunds = await refund_agent(ctx, order_id)
        if refunds is None:
            return degraded("REFUND_SOURCE_UNAVAILABLE", ["get_order"])
        if refunds["code"] != "NO_REFUND":
            return await resolve_refund_issue(ctx, order_id, refunds)
    if hint in ("payment", "canceled", "unavailable") or status in ("canceled", "unavailable"):
        return await resolve_payment_issue(ctx, order_id, order)
    if hint in ("late", "not_received") or status == "delivered":
        return await resolve_delivery_issue(ctx, order_id, order, hint)
    return degraded("UNCLASSIFIED_COMPLAINT", ["get_order"])
