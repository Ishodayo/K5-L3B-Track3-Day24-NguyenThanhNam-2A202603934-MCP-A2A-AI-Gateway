"""Rule-based follow-up answers, only from an output that already exists (no LLM)."""

from __future__ import annotations

from typing import Any


def answer(question: str, output: dict[str, Any] | None) -> str:
    if not output:
        return "Chưa có kết quả điều tra trong cuộc hội thoại này. Hãy nhập case_id trước."
    q = question.lower()
    a = output["assessment"]
    finance = output["financial_resolution"]
    parties = output["root_cause_analysis"]["responsible_parties"]
    parts: list[str] = []
    if any(k in q for k in ("hoàn", "refund", "bao nhiêu", "tiền", "amount")):
        lines = "; ".join(f"{line['reason_code']} {line['amount_brl']} BRL ({line['entity_id']})"
                          for line in finance["refund_lines"]) or "không có dòng hoàn"
        parts.append(f"Hoàn {finance['recommended_refund_brl']} BRL: {lines}.")
    if any(k in q for k in ("ai", "chịu", "trách nhiệm", "responsible", "lỗi")):
        who = ", ".join(f"{p['party_type']}" + (f" {p['party_id']}" if p["party_id"] else "")
                        for p in parties) or "không bên nào (không có lỗi cần xử lý)"
        parts.append(f"Bên chịu trách nhiệm: {who}.")
    if any(k in q for k in ("bằng chứng", "evidence", "ref", "chứng cứ")):
        parts.append("Evidence đã trích: " + ", ".join(output["evidence_refs"]) + ".")
    if any(k in q for k in ("xung đột", "conflict", "lệch")):
        conflicts = output["data_conflicts"]
        parts.append("Xung đột dữ liệu: " + ("; ".join(
            f"{c['field']} chọn {c['selected_source']} ({c['resolution_code']})"
            for c in conflicts) if conflicts else "không có") + ".")
    if any(k in q for k in ("vấn đề", "kết luận", "issue", "vì sao", "tại sao", "trạng thái",
                            "hành động", "làm gì")) or not parts:
        cause = output["root_cause_analysis"]["ranked_causes"][0]["cause_code"]
        parts.append(f"Kết luận: {a['primary_issue']} ({a['case_status']}, confidence "
                     f"{a['confidence']}), nguyên nhân {cause}, hành động "
                     f"{', '.join(output['resolution_actions'])}.")
    return " ".join(parts)
