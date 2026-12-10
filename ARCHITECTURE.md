# Architecture Record · Day 24 · Track 3

Nguyễn Thành Nam · 2A202603934. Code: `src/student_agent/workflow.py`. Không dùng LLM: coordinator đọc lời khách bằng luật từ khoá (`complaint_hint`), mọi kết luận lấy từ evidence MCP.

## 1. System overview

```text
inputs/<case_id>.json
      │  (CLI ghi case_received)
      ▼
Coordinator ── complaint_hint(lời khách) ─► route(hint, order_status)
      │ task_assigned                                   │
      ├─► order-agent ──── get_order, get_order_items ──┤
      ├─► refund-agent ─── get_refunds ─────────────────┤   ResilientGateway
      ├─► payment-agent ── get_payments ────────────────┼─► (idempotency, retry, timeout)
      ├─► shipment-agent ─ get_shipment ────────────────┤        │ MCP/HTTP + Bearer key
      └─► policy-agent ─── get_policy(topic) ───────────┘        ▼
      │ handoff (decision_code + evidence_refs)            day24 mock-server ─► audit.jsonl
      ▼
Finding (bản nháp) ─► Verifier (không gọi tool) ─► PASS hoặc hạ cấp
      │ verification_completed
      ▼
outputs/<case_id>.json + traces/trace.jsonl (CLI ghi case_finalized)
```

Thứ tự định tuyến trong `route()`:
1. order-agent luôn chạy trước. Đơn `found=false` → `insufficient_evidence` (trích ref của chính lời gọi đó).
2. Khách hỏi hoàn tiền hoặc đơn `canceled` → refund-agent. Có refund `failed` → `refund_failed`; `pending` và ngày khách hỏi ≤ `expected_by` → `refund_pending`.
3. Lời khách về thanh toán / huỷ / hết hàng, hoặc đơn `canceled` / `unavailable` → payment-agent (`canceled_order_paid`, `unavailable_order_paid`, `duplicate_charge`, `payment_mismatch`, `valid_split_payment`).
4. Lời khách về giao trễ / chưa nhận, hoặc đơn `delivered` → shipment-agent (`late_delivery_seller`, `late_delivery_logistics`, `unsupported_claim`).

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case` (input), handoff của các agent | Đoán hướng từ lời khách, giao việc, ghép `Finding` thành output. **Không gọi tool.** | `task_assigned` (target + decision_code), output cuối |
| Order/item | `order_id` | Gọi `get_order`, `get_order_items`: tồn tại không, trạng thái, item, seller, tiền hàng + ship | `handoff` `ORDER_<STATUS>` / `ORDER_NOT_FOUND` / `ORDER_UNREACHABLE` |
| Payment | `order_id`, tổng tiền hàng + ship từ order-agent | Gọi `get_payments`: tổng capture, capture trùng (cùng `authorization_id` + số tiền), thu thừa, trả nhiều phần | `handoff` `DUPLICATE_CAPTURE` / `OVERCHARGE` / `SPLIT_MATCHES_TOTAL` / `SINGLE_CAPTURE` |
| Shipment | `order_id` | Gọi `get_shipment`: hãng, giờ bàn giao, ngày giao theo hãng, ngày hẹn | `handoff` `SHIPMENT_FOUND` / `SHIPMENT_NOT_FOUND` |
| Refund | `order_id`, `received_at` của case | Gọi `get_refunds`: refund lỗi, refund đang chờ trong / quá SLA | `handoff` `REFUND_FAILED` / `REFUND_PENDING_WITHIN_SLA` / `REFUND_PENDING_PAST_SLA` / `NO_REFUND` |
| Policy | `topic` | Gọi `get_policy(topic)` cho `refund`, `payments`, `late_delivery`, `refund_sla`, `data_sources` | `policy_decided` `APPLY_<TOPIC>` + `handoff` |
| Verifier | `Finding` nháp + evidence đã nhận trong case | Kiểm bất biến (mục 6). **Không gọi tool.** | `verification_completed` `PASS` hoặc `DOWNGRADED_<lý do>` |

Mỗi agent chỉ gọi tool của miền mình (bảng trên); quyền này nằm trong code: chỉ hàm của agent đó gọi `ctx.fetch(...)` với tool tương ứng.

## 3. Giao tiếp giữa các agent

- **Envelope**: mọi agent dùng chung `CaseContext` của một case (`case`, `gateway`, `trace`, `evidence` theo khoá tool, `failed_tools`). Coordinator truyền tham số tối thiểu (`order_id`, tổng tiền, `hint`); agent trả về một dict tóm tắt (ví dụ `{"pattern": "OVERCHARGE", "captured_total": ...}`), không trả dữ liệu thô cho agent khác.
- **Correlation**: mọi lời gọi và event đều mang `case_id`; `CaseContext` tạo mới cho từng case nên evidence không đi qua case khác. CLI gọi `gateway.forget_case(case_id)` sau mỗi case.
- **Handoff**: agent chỉ handoff về `coordinator` sau khi đã emit `tool_result_consumed` cho evidence nó dùng; `decision_code` là mã quan sát được (không có nội dung suy luận).
- **Timeout / vòng lặp**: timeout và retry nằm ở `ResilientGateway` (60 s/lần gọi, 3 lần). Luồng là cây cố định (order → tối đa 3 specialist → verifier), không có agent nào gọi lại coordinator, nên không có vòng lặp. Mỗi case tối đa 5 lời gọi MCP (ví dụ đơn huỷ chưa có refund: 2 order + 1 refund + 1 payment + 1 policy).

## 4. Evidence lifecycle

1. `ctx.fetch(agent, tool, ...)` gọi `gateway.try_call`. `mcp_gateway.py` đã validate envelope theo `mcp-evidence-response-v1` (sai contract → `INVALID_RESPONSE`).
2. Thành công: lưu evidence vào `ctx.evidence[key]` (key = tên tool, hoặc `policy:<topic>`), emit ngay `tool_result_consumed` với `actor` = agent và `evidence_refs` = ref đó.
3. Mỗi `Finding` khai báo `cite` = danh sách key evidence **thật sự** hỗ trợ kết luận (ví dụ `duplicate_charge` trích order, items, payments, policy payments; không trích shipment). `build_output` đổi key thành ref.
4. Verifier kiểm mọi key trong `cite` có trong `ctx.evidence` của case; ref không bao giờ được tự tạo hay chép.
5. `found=false` vẫn là evidence: case đơn không tồn tại trích đúng ref `get_order` đó.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Agent dùng `try_call`: hết retry thì agent tự hạ case xuống `insufficient_evidence` / `needs_investigation`, confidence 0,3, chỉ trích ref đã nhận (ví dụ `SHIPMENT_SOURCE_UNAVAILABLE`). CLI fallback (`fallback.py`) chỉ còn là lưới an toàn | `handoff` `<DOMAIN>_UNREACHABLE`, cause code `<DOMAIN>_SOURCE_UNAVAILABLE` |
| Not found | Không: cache âm theo idempotency key | Evidence `found=false` là bằng chứng vắng mặt → `insufficient_evidence` | `handoff` `ORDER_NOT_FOUND` |
| Response sai evidence contract | Không | Coi như tool không trả được (agent hạ cấp), không dùng dữ liệu đó | `handoff` `<DOMAIN>_UNREACHABLE` |
| LLM lỗi / timeout / JSON hỏng | Không áp dụng: bài này không dùng LLM | Luật từ khoá là đường chính | Không trace prompt |
| Source conflict | Không | Hỏi `get_policy("data_sources")`; policy: carrier tracking (shipment) thắng order record → dùng `shipment.delivered_at`, ghi `data_conflicts` (`field`, `sources`, `selected_source`, `resolution_code=CARRIER_TRACKING_AUTHORITATIVE`). Policy không lấy được → hạ cấp | `policy_decided` `APPLY_DATA_SOURCES` |
| Invalid specialist result | Không | Verifier phát hiện vi phạm bất biến → thay bằng `insufficient_evidence` / `needs_investigation`, không "sửa cho đẹp" | `verification_completed` `DOWNGRADED_<lý do>` |

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`).

## 6. Verification invariants

Verifier (`verify()`) kiểm trước khi chốt:
1. **Money totals**: `recommended_refund_brl` = tổng `refund_lines` (làm tròn 2 số), không có dòng âm; `action_required` có dòng hoàn thì tổng > 0.
2. **Status / refund / action**: `no_action` thì không hoàn tiền; `action_required` phải có ít nhất 1 action.
3. **Evidence ownership**: mọi evidence được trích phải có trong `ctx.evidence` của chính case này; kết luận khác `insufficient_evidence` phải trích ít nhất 1 evidence.
4. **Entity scope**: mọi `payment_reference` và `entity_id` của refund line phải xuất hiện trong evidence payment/refund của case (hoặc là `order_id` của case).
5. **Responsibility**: bên `seller` phải có `party_id` nằm trong `seller_ids` lấy từ `get_order_items`.
6. **Confidence bounds**: confidence trong [0, 1]; `insufficient_evidence` thì confidence ≤ 0,5 và không hoàn tiền.
7. **Schema**: CLI validate output theo `l3a-output-v2` và mỗi trace event theo `trace-event-v1`.

Vi phạm bất kỳ điều nào → hạ cấp và ghi `DOWNGRADED_<điều đầu tiên vi phạm>`. Lần chạy `final`: 100/100 `PASS`.

## 7. Reproducibility

- Python 3.11, `pip install -e ".[dev]"` theo `pyproject.toml`; không dùng LLM (`LLM_PROVIDER` để trống), không seed ngẫu nhiên trong workflow (luật xác định).
- Chạy tuần tự từng case (concurrency 1, do CLI); 389 lời gọi MCP cho 100 case khi không lỗi.
- Lệnh: `day24 mock-server` (không `--fault-rate`) → `day24 run --note "final"` → `day24 validate` → `day24 package` → `day24 verify --mssv 2A202603934`.
- Thí nghiệm: `day24 mock-server --fault-rate F` với F ∈ {0; 0,05; 0,2}. Lỗi tiêm của server là ngẫu nhiên không seed, nên số retry dao động giữa các lần chạy.
- `MCP_API_KEY` chỉ nằm trong `.env` (không commit).
