# Báo cáo Day 24 · Track 3 · Nguyễn Thành Nam · 2A202603934

Fork: https://github.com/Ishodayo/K5-L3B-Track3-Day24-NguyenThanhNam-2A202603934-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `1447832` ("Du doan thi nghiem", 2026-12-10 09:19:14 UTC), trước lần chạy `fault=0` đầu tiên (cột `at` = 09:19:27Z trong `results/runs.csv`).

Cơ sở dự đoán: lần chạy `dev` cuối (`workflow_sha` cc3178e…) có 389 `requests`, 0 retry. Server tiêm lỗi 503 độc lập cho mỗi lời gọi với xác suất `F`; `ResilientGateway` thử tối đa 3 lần. Kỳ vọng retry ≈ `requests` × (F + F²), xác suất một request hỏng hẳn = F³. Agent của tôi gọi tool bằng `try_call`, nên tool hỏng hẳn **không** thành fallback của CLI mà agent tự hạ case xuống `insufficient_evidence` / `needs_investigation`: lỗi sẽ hiện ở cột `failures`, còn `fallback_cases` dự đoán vẫn là 0.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm; 389 requests = 389 server_calls như lần `dev`. |
| `fault=0.05` | ≈ 20 (389 × 0,0525) | 0 | Xác suất hỏng cả 3 lần = 0,05³ = 0,000125, kỳ vọng 0,05 request hỏng trên 389, nên `failures` ≈ 0 và mọi case vẫn ra kết luận như `fault=0`. |
| `fault=0.2` | ≈ 90–95 (389 × 0,24 ≈ 93) | 0 | Xác suất hỏng cả 3 lần = 0,008, kỳ vọng ≈ 3 request hỏng hẳn → `failures` ≈ 3 và khoảng 2–3 case bị agent hạ xuống `insufficient_evidence`; vì dùng `try_call` nên CLI không ghi fallback. `requests` có thể giảm vài lời gọi vì case bị hạ cấp dừng sớm. `server_calls` ≈ requests + retries ≈ 480. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- `fault=0`: đúng hoàn toàn (0 retry, 0 failure, 0 fallback, 389 requests = 389 server_calls).
- `fault=0.05`: dự đoán ≈ 20 retry, đo được **24**; `failures` = 0 và `fallback_cases` = 0 đúng như dự đoán. Chênh 4 retry nằm trong dao động ngẫu nhiên: số lỗi tiêm là biến nhị thức với kỳ vọng ≈ 20,4 và độ lệch chuẩn ≈ √(389 × 0,05 × 0,95) ≈ 4,3, nên 24 chỉ cách kỳ vọng chưa tới 1 độ lệch chuẩn.
- `fault=0.2`: dự đoán ≈ 93 retry, ≈ 3 failure, 0 fallback; đo được **98 retry, 2 failure (transient), 0 fallback**, `requests` giảm từ 389 xuống **388**, `server_calls` = **486** (dự đoán ≈ 480). Phần cơ chế đúng: 2 request hỏng hẳn sau 3 lần thử, agent bắt bằng `try_call` và tự hạ 2 case (`L3A_MOCK_025`, `L3A_MOCK_081`) xuống `insufficient_evidence`, nên CLI không ghi fallback nào. `requests` giảm 1 vì case 081 dừng trước bước gọi tiếp theo. Sai số về số lượng (2 so với 3) cũng là ngẫu nhiên: kỳ vọng 389 × 0,008 ≈ 3,1.
- Điều tôi chưa lường hết: `fallback_cases` = 0 ở cả 3 mức **không** có nghĩa là hệ thống không mất gì ở `fault=0.2`. Tổn thất nằm ở cột `failures` và ở 2 case bị hạ cấp, nên phải đọc hai cột này cùng nhau.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | b74da22250a1 | 389 | 389 | 0 | 0 | 0 |
| `fault=0.05` | b74da22250a1 | 389 | 413 | 24 | 0 | 0 |
| `fault=0.2` | b74da22250a1 | 388 | 486 | 98 | 2 | 0 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? Ở `fault=0.05`, retry che **toàn bộ**: 24 lỗi 503 đều được thử lại thành công, `failures` = 0, 100/100 case ra cùng kết luận như `fault=0`. Ở `fault=0.2`, retry che được 98 lỗi nhưng 2 request hỏng cả 3 lần (xác suất 0,2³ = 0,008 mỗi request), nên `failures` = 2. Với RetryPolicy 3 lần, mức lỗi còn "gần như vô hại" trên 389 request là khi 389 × F³ < 1, tức F < khoảng 0,14.
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? `requests` đếm lời gọi logic từ agent; mỗi lần retry là một lời gọi thật nữa tới server. Vì vậy `server_calls` = `requests` + `retries`: `fault=0.05`: 413 = 389 + 24 (hơn 6,2 %); `fault=0.2`: 486 = 388 + 98 (hơn 25,3 %). Ở `fault=0` hai số bằng nhau (389), và `cache_hits` = 0 ở cả 3 mức vì workflow không gọi lặp cùng `(case_id, tool, args)`.
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? `fallback_cases` = 0 vì agent dùng `try_call`, nhưng 2 case bị **agent tự hạ cấp**: `L3A_MOCK_025` (`get_shipment` hỏng hẳn → `SHIPMENT_SOURCE_UNAVAILABLE`) và `L3A_MOCK_081` (`get_policy("refund_sla")` hỏng hẳn → `POLICY_UNAVAILABLE`). Ở `fault=0` hai case này là `late_delivery_logistics` (hoàn 16,13 BRL tiền ship) và `refund_failed` (hoàn lại 99,34 BRL). Ở `fault=0.2` chúng thành `insufficient_evidence` / `needs_investigation`, confidence 0,3, không hoàn tiền, chỉ trích các ref đã thật sự nhận (1 và 2 ref). Nghĩa là kết luận sai nghiệp vụ nhưng không bịa: an toàn hơn đoán, và người vận hành sẽ xử lý lại. Vì bài chấm theo lần chạy cuối, tôi chạy lại `final` với server không lỗi.

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Trên 11 kịch bản, hệ naive crash 8 lần; hệ resilient không crash lần nào (7 OK, 4 FALLBACK về `insufficient_evidence` hoặc luật).

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- `server_503_twice`: naive crash ngay lời gọi đầu (1 call, `RuntimeError: 503`). Resilient dùng `classify()` xếp lỗi chứa "503" / "try again" (`TRANSIENT_MARKERS`) vào `ErrorKind.TRANSIENT`, rồi `_call_with_retry` thử lại tối đa `RetryPolicy.max_attempts` = 3 lần với backoff mũ có jitter (0,5 s, 1 s…): 2 retry, lần thứ 3 thành công, 4 server call, case OK.
- `duplicate_calls`: naive gửi 5 lời gọi giống nhau tới server (5 calls, 5 ref audit khác nhau cho cùng một dữ liệu). Resilient tính `idempotency_key(case_id, tool, args)`, gộp các lời gọi đang bay (`inflight_joins`) và trả kết quả đã cache: chỉ 2 server call, 3 lần dedup. Đây cũng là lý do `server_calls` ≤ `requests` khi không có lỗi.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

Số liệu và ref lấy từ lần chạy `final` (`fault=0`).

### 3.1 Một case `insufficient_evidence`

**`L3A_MOCK_007`**. Khách: "I paid for order 17730abf… and never heard back. What happened?". Lời khách không nói rõ vấn đề, coordinator đoán hướng `unknown` và vẫn giao order-agent trước. Order-agent gọi `get_order` → `data.found=false` kèm warning "entity not found in source system" (ref `ev_MOCK_7ZOTHmg-WLkxrZYHiAvG7K5WPC625-KZ`). Vì đơn không tồn tại trong hệ thống nên không có gì để kiểm thanh toán hay giao hàng, và agent không gọi thêm tool nào. Kết luận: `insufficient_evidence`, `needs_investigation`, confidence 0,3, hoàn 0 BRL, hành động `ESCALATE_TO_MANUAL_REVIEW`, trích đúng 1 ref vắng mặt ở trên. Verifier: `PASS`.
Vì sao không phải `unsupported_claim`: `unsupported_claim` cần **có** evidence nói ngược lời khách (ví dụ đơn đã giao đúng hạn). Ở đây không có evidence nào về đơn, chỉ có bằng chứng là đơn không tồn tại, nên không thể nói khách sai, chỉ có thể nói chưa đủ căn cứ. Cả bộ case có 9 case kiểu này.

### 3.2 Một case có `data_conflicts`

**`L3A_MOCK_094`**. Khách: "arrived 18 days late. I want compensation." Order-agent: `get_order` (`ev_MOCK_Uxwj0ZdeSOz25JU5VMwYcdoRNPKUkHWr`) cho `order_delivered_customer_date` = 2017-12-28 17:19, ngày hẹn 2017-12-13; `get_order_items` (`ev_MOCK_Nx3f_ORNON9PEZKqVOFJcHABb6cTTdVZ`) cho 1 item, `shipping_limit_date` 2017-11-30 13:16:46, `freight_value` 92,51. Shipment-agent: `get_shipment` (`ev_MOCK_QHa5jP7vN9TqD9z4tovD-JwughDeAZHQ`) cho `delivered_at` = **2017-12-29** 20:19, tức lệch 1 ngày so với order. Policy-agent hỏi `get_policy("data_sources")` (`ev_MOCK_wHTnYTcPJKwGQiAn4-H33sg_vSelUTzS`): carrier tracking thắng order record, nên dùng 2017-12-29 và ghi `data_conflicts` = `delivered_at`, nguồn `order.order_delivered_customer_date` / `shipment.delivered_at`, chọn `shipment.delivered_at`, `CARRIER_TRACKING_AUTHORITATIVE`. Trễ 16 ngày lịch (khách nói 18, không dùng số của khách). Lỗi do ai: bàn giao cho hãng lúc 2017-11-30 **21:52:37**, sau hạn 2017-11-30 **13:16:46** **cùng ngày nhưng muộn giờ**, nên là lỗi seller. `get_policy("late_delivery")` (`ev_MOCK_7ONJkePKnHIJPF0dK_U2e56gOGid9p8A`): hoàn toàn bộ phí ship. Kết luận: `late_delivery_seller`, `action_required`, confidence 0,9, hoàn **92,51 BRL** (dòng `LATE_DELIVERY_FREIGHT_REFUND`, entity là order), bên chịu trách nhiệm seller `7c67e144…`. Ở case này xung đột không đổi kết luận trễ/không trễ (cả hai ngày đều sau ngày hẹn), nhưng vẫn phải ghi lại nguồn đã chọn. Nếu chỉ so theo ngày bàn giao thì sẽ nhầm thành lỗi hãng vận chuyển.

### 3.3 Một case bạn làm sai hoặc không chắc

**`L3A_MOCK_005`** (không chắc phần bên chịu trách nhiệm). Khách: "item out of stock and I was charged anyway." `get_order` (`ev_MOCK_m9Am4ZX0rt-W8ICxVoRnlG-AvsgYiDUW`): `order_status = unavailable`; `get_order_items` (`ev_MOCK_sRnztd3LZEEPseoVb2068nHMEj5RWPq2`): `items: []`; `get_payments` (`ev_MOCK_XaZUBGA0CjLncrzPF-tjptd4ehSWLDQH`): 1 capture 245,66 BRL; `get_policy("refund")` (`ev_MOCK_JYS4wFKF-1k2OiwT0nbw3TimS95tzCKp`): hoàn toàn bộ số đã capture. Kết luận: `unavailable_order_paid`, hoàn **245,66 BRL**, confidence 0,9. Phần tôi chắc: loại vấn đề và số tiền (policy nói rõ). Phần tôi **không chắc**: bên chịu trách nhiệm. Hết hàng thường là lỗi seller, nhưng `items` rỗng nên không có `seller_id`, và GUIDE dặn không đoán id để gọi `get_seller`. Tôi chọn `platform` (sàn nhận tiền của đơn không bán được) thay vì `seller` với `party_id=null`, để không vi phạm bất biến "seller phải có trong `seller_ids`". Policy `refund` không nói ai chịu trách nhiệm, nên nếu đáp án là `seller` thì 9 case `unavailable_order_paid` sẽ mất điểm ở phần này. Cách sửa: hỏi coach, hoặc nếu có tool cho biết seller của listing hết hàng thì gọi tool đó thay vì đoán. Cùng mức không chắc: `payment_mismatch` tôi gán `platform` và `canceled_order_paid` gán `platform`, vì policy chỉ nói số tiền, không nói bên chịu trách nhiệm.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Refund, trừ trùng, thu thừa và xung đột nguồn là dữ liệu sinh, rất "sạch": mọi refund `pending` đều được hỏi trước `expected_by`, xung đột chỉ có ở trường `delivered_at` (6 case). Vì vậy nhánh `REFUND_PENDING_PAST_SLA` và xung đột ở trường khác chưa bao giờ được kiểm trên dữ liệu thật; độ chính xác của luật trên 100 case mô phỏng không nói được gì về dữ liệu vận hành thật. |
| Lời khiếu nại sinh từ mẫu câu | Bộ luật từ khoá (`complaint_hint`) chỉ khớp khoảng 20 mẫu câu tiếng Anh có trong bộ case. Tin nhắn thật (tiếng Bồ Đào Nha, viết tắt, nhiều vấn đề trong một tin) sẽ rơi vào `unknown`. Hệ vẫn đỡ được một phần vì định tuyến dựa cả vào `order_status`, nhưng case "hỏi chung chung về đơn đã giao" sẽ bị đẩy sang shipment-agent theo mặc định. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi 503 độc lập, đều theo từng lời gọi, không có độ trễ mạng thật, không có outage kéo dài. Số đo `fault=0.2`: 98 retry, 2 failure trên 388 request chỉ đúng với mô hình lỗi đó; với outage theo cụm (nhiều lời gọi liên tiếp cùng hỏng), retry 3 lần với backoff tối đa vài giây sẽ hỏng nhiều hơn hẳn mức F³ = 0,008. |
| Chấm bằng scorer so với đáp án có sẵn | Tôi không có đáp án, nên mọi nhận xét "đúng" ở báo cáo chỉ dựa vào policy và việc phân bố 11 loại ra đều (9 case/loại, `canceled_order_paid` 10). Các lựa chọn bên chịu trách nhiệm ở mục 3.3 có thể lệch với đáp án mà tôi không đo được; điểm thật cũng không phản ánh đánh giá của nhân viên chăm sóc khách hàng. |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

- **AI**: Claude (Anthropic, qua Claude Code) hỗ trợ viết `workflow.py`, `ARCHITECTURE.md`, khung báo cáo này và chạy các lệnh `day24`. Tôi làm theo từng checkpoint, sau mỗi bước đọc lại code, output và trace rồi mới đồng ý làm tiếp. Dự đoán ở mục 0 được commit trước khi chạy thí nghiệm.
- **Tài liệu**: README, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `RUBRIC.md`, `RULES.md`, schema trong `contracts/`, và nội dung `get_policy` của server.
- **Người**: không trao đổi với bạn học về bài này.

## 6. Bonus (nếu làm)

### Bài 1 · MCP Apps (`advanced/case_review/`)

- **Server `case-review`** (`server.py`, dùng `mcp.server.apps.Apps` của gói `mcp` 2.3.0): `review_case(case_id)` gắn UI `ui://case-review/review.html` và trả `structuredContent` gồm kết luận, refund + `refund_lines`, `responsible_parties`, `data_conflicts`, timeline trace, và từng `evidence_ref` kèm agent đã `tool_result_consumed` nó (hoặc "không liên kết"). Tool còn trả `content` dạng text cho host không hỗ trợ Apps. `flag_case(case_id, reason_code)` chỉ cho UI gọi (`visibility=["app"]`), idempotent, ghi `review/flags.jsonl`, không sửa `outputs/`. Ngoài ra có `list_cases`, `list_flagged`. Server chỉ đọc `outputs/` và `traces/`, không gọi Evidence Gateway. `case_id` được kiểm bằng `CASE_ID_PATTERN` trước khi ghép đường dẫn, `reason_code` theo `^[A-Z][A-Z0-9_]{2,79}$`.
- **UI** (`review.html`): HTML tự chứa, tự cài giao thức JSON-RPC qua `postMessage` (`ui/initialize` với `protocolVersion` 2026-01-26 → `ui/notifications/initialized` → nhận `tool-input` / `tool-result` → `tools/call` để gọi `flag_case` → `size-changed`). UI chỉ nhận message có `event.source === window.parent` và chỉ render bằng `textContent`.
- **Test** (`advanced/tests/test_case_review.py`, client in-process `async with Client(server)`): 10 test đều pass. Các test kiểm metadata UI, MIME `text/html;profile=mcp-app`, phát hiện ref không liên kết (kể cả ref chỉ được dùng ở case khác), từ chối `../secrets`, `flag_case` gọi 2 lần chỉ ghi 1 dòng và không đổi file output.
- **Demo**: không cài được `examples/basic-host` của repo ext-apps (môi trường không có npm/mạng tới registry), nên tôi viết một host tối giản `demo_host.py`. Host này nhúng UI trong iframe `sandbox="allow-scripts"`, trả lời `ui/initialize` và chuyển `tools/call` sang server. Trên dữ liệu của lần chạy `final`, tôi duyệt 3 case `L3A_MOCK_094`, `L3A_MOCK_007`, `L3A_MOCK_005` và đánh dấu `L3A_MOCK_005` với `RESPONSIBILITY_DOUBT` (case không chắc ở mục 3.3). Bấm lần 2 thì UI báo "Đã đánh dấu từ trước", và `review/flags.jsonl` chỉ có 1 dòng.
- Ảnh: `advanced/case_review/screenshots/review_L3A_MOCK_094.png`, `review_L3A_MOCK_007.png`, `review_L3A_MOCK_005.png`, `flag_L3A_MOCK_005.png`.

![Duyệt case L3A_MOCK_094](../../advanced/case_review/screenshots/review_L3A_MOCK_094.png)
![Đánh dấu case L3A_MOCK_005](../../advanced/case_review/screenshots/flag_L3A_MOCK_005.png)

Trả lời câu hỏi thảo luận:
1. Tách server duyệt khỏi Evidence Gateway để kênh của người vận hành không có quyền tạo hay sửa evidence. Server duyệt chỉ đọc kết quả, nên lỗi hoặc thao tác ở UI không thể làm bẩn audit và provenance.
2. Nên để người duyệt trước khi hoàn tiền khi confidence thấp (ví dụ < 0,7), khi có `data_conflicts`, khi số tiền lớn (ví dụ case 010: 1528,99 BRL), hoặc khi bên chịu trách nhiệm do tôi tự chọn chứ policy không nói (như 3.3).
3. Không được đưa qua `postMessage`: `.env`, `MCP_API_KEY` hay mọi khoá, prompt/chain-of-thought, và dữ liệu cá nhân của khách ngoài phạm vi case (UI chỉ nhận id và mã quyết định).

### Bài 2 · AG-UI (`advanced/agui/`)

- **Backend** (`app.py`, gói `ag-ui-protocol`): `POST /agent` nhận `RunAgentInput`, stream SSE. Khi có `case_id`, backend chạy **chính** `solve_case` của bài và không sửa dòng nào. Gateway và trace được bọc bằng `ObservingGateway` / `ObservingTrace` (`observers.py`). Mỗi lời gọi MCP thành `TOOL_CALL_START → ARGS → END → RESULT`, trong đó `RESULT` chỉ có `evidence_ref`, `domain`, `found`, `attempts` (số lần gọi server, nên thấy được retry), không có dữ liệu khách. Mỗi `task_assigned` / `handoff` thành `STEP_STARTED` / `STEP_FINISHED` (tên step là agent). Mỗi trace event thành `STATE_DELTA add /timeline/-`. Output cuối thành `STATE_DELTA replace /output` + `/status = done` và một tin nhắn tóm tắt. Trace demo ghi vào `traces/agui-trace.jsonl`, không trộn vào trace nộp bài. Solver lỗi (kể cả `NotImplementedError`) thì đóng các step đang mở rồi kết thúc bằng `RUN_ERROR` có thông báo rõ. Nếu client ngắt kết nối giữa chừng, task điều tra bị huỷ.
- **Chat** (`chat.py`): trả lời theo luật, **chỉ** từ output đã lưu theo `threadId`. Không dùng LLM nên không cần đi qua `llm_gateway.py`. Thread khác chưa có output thì trả lời "Chưa có kết quả điều tra".
- **Frontend** (`index.html`): HTML/JS thuần, tự parse SSE từ `fetch` và tự áp JSON Patch (add / replace / remove). Mỗi lúc chỉ chạy một lần để hai stream không chen nhau trên timeline.
- **Test** (`advanced/tests/test_agui.py`, chạy `solve_case` thật với mock Evidence Gateway thật in-process trên một world nhỏ): 5 test pass. (1) Thứ tự event: `RUN_STARTED` đầu, đúng một event kết thúc ở cuối, mỗi `messageId` đủ START/CONTENT/END, mỗi `toolCallId` đủ 4 event, `STEP_*` khớp tên. (2) Áp `STATE_SNAPSHOT` + mọi `STATE_DELTA` cho ra `status = "done"`, `output.case_id` đúng và timeline có đủ 5 loại event bắt buộc. (3) Câu hỏi tiếp "hoàn bao nhiêu?" cùng `threadId` được trả lời "12.0 BRL" từ output vừa có, thread khác thì không. (4) Solver ném `NotImplementedError` thì stream kết thúc bằng `RUN_ERROR`. (5) Với `fault_rate` 0,4 có tool call `attempts > 1` mà run vẫn `RUN_FINISHED`.
- **Demo**: mock server chạy `--fault-rate 0.05`. Ở case `L3A_MOCK_003`, `get_refunds` bị lỗi 503 hai lần, UI tô vàng "⟳ 2 retry", lần thử thứ 3 thành công, và cả 5 tool call vẫn hoàn tất với `status = done`. Kết quả là `canceled_order_paid`, hoàn 187,67 BRL, giống lần chạy `final`. Sau đó tôi hỏi 3 câu trong chat ("hoàn bao nhiêu?", "ai chịu trách nhiệm?", "bằng chứng nào?") và cả 3 đều được trả lời từ output đó. Ảnh: `advanced/agui/screenshots/agui_timeline_chat.png`.

![AG-UI timeline và chat](../../advanced/agui/screenshots/agui_timeline_chat.png)

Trả lời câu hỏi thảo luận:
1. `TOOL_CALL_RESULT` chỉ mang tóm tắt vì frontend là kênh ít tin cậy nhất: dữ liệu đơn hàng, thanh toán, khách hàng không cần cho người xem timeline. Gửi cả khối dữ liệu làm lộ thông tin cá nhân và làm stream nặng. `evidence_ref` đã đủ để truy ngược trong audit khi cần.
2. Gửi lại `STATE_SNAPSHOT` khi bắt đầu một lần điều tra mới (state cũ không còn đúng), khi client kết nối lại hoặc bị lỡ event, hoặc khi số delta tích luỹ lớn hơn cả state. Các thay đổi nhỏ, tăng dần (thêm một dòng timeline) thì dùng `STATE_DELTA`.
3. Khi người dùng đóng tab, backend nên huỷ task điều tra (code đã `task.cancel()` khi generator SSE bị đóng) để không tốn thêm lời gọi MCP. Những gì đã ghi (audit, trace demo) vẫn giữ nguyên. Nếu cần chạy tiếp thì đó phải là một run mới.
