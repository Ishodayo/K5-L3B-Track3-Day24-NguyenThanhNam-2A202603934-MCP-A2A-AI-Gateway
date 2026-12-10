# Báo cáo Day 24 · Track 3 · Nguyen Thanh Nam · 2A202603934

Fork: https://github.com/Ishodayo/K5-L3B-Track3-Day24-NguyenThanhNam-2A202603934-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `1447832` ("Du doan thi nghiem", 2026-12-10 09:19:14 UTC), trước lần chạy `fault=0` đầu tiên (cột `at` = 09:19:27Z trong `results/runs.csv`).

Cơ sở dự đoán: lần chạy `dev` cuối (`workflow_sha` cc3178e…) có 389 `requests`, 0 retry. Server tiêm lỗi 503 độc lập cho mỗi lời gọi với xác suất `F`; `ResilientGateway` thử tối đa 3 lần. Kỳ vọng retry ≈ `requests` × (F + F²), xác suất một request hỏng hẳn = F³. Agent của mình gọi tool bằng `try_call`, nên tool hỏng hẳn **không** thành fallback của CLI mà agent tự hạ case xuống `insufficient_evidence` / `needs_investigation`: lỗi sẽ hiện ở cột `failures`, còn `fallback_cases` dự đoán vẫn là 0.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm; 389 requests = 389 server_calls như lần `dev`. |
| `fault=0.05` | ≈ 20 (389 × 0,0525) | 0 | Xác suất hỏng cả 3 lần = 0,05³ = 0,000125, kỳ vọng 0,05 request hỏng trên 389, nên `failures` ≈ 0 và mọi case vẫn ra kết luận như `fault=0`. |
| `fault=0.2` | ≈ 90–95 (389 × 0,24 ≈ 93) | 0 | Xác suất hỏng cả 3 lần = 0,008, kỳ vọng ≈ 3 request hỏng hẳn → `failures` ≈ 3 và khoảng 2–3 case bị agent hạ xuống `insufficient_evidence`; vì dùng `try_call` nên CLI không ghi fallback. `requests` có thể giảm vài lời gọi vì case bị hạ cấp dừng sớm. `server_calls` ≈ requests + retries ≈ 480. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- `fault=0`: đúng hoàn toàn (0 retry, 0 failure, 0 fallback, 389 requests = 389 server_calls).
- `fault=0.05`: dự đoán ≈ 20 retry, đo được **24**; `failures` = 0 và `fallback_cases` = 0 đúng như dự đoán. Chênh 4 retry nằm trong dao động ngẫu nhiên: số lỗi tiêm là biến nhị thức với kỳ vọng ≈ 20,4 và độ lệch chuẩn ≈ √(389 × 0,05 × 0,95) ≈ 4,3, nên 24 chỉ cách kỳ vọng chưa tới 1 độ lệch chuẩn.
- `fault=0.2`: dự đoán ≈ 93 retry, ≈ 3 failure, 0 fallback; đo được **98 retry, 2 failure (transient), 0 fallback**, `requests` giảm từ 389 xuống **388**, `server_calls` = **486** (dự đoán ≈ 480). Phần cơ chế đúng: 2 request hỏng hẳn sau 3 lần thử, agent bắt bằng `try_call` và tự hạ 2 case (`L3A_MOCK_025`, `L3A_MOCK_081`) xuống `insufficient_evidence`, nên CLI không ghi fallback nào. `requests` giảm 1 vì case 081 dừng trước bước gọi tiếp theo. Sai số về số lượng (2 so với 3) cũng là ngẫu nhiên: kỳ vọng 389 × 0,008 ≈ 3,1.
- Điều mình chưa lường hết: `fallback_cases` = 0 ở cả 3 mức **không** có nghĩa là hệ thống không mất gì ở `fault=0.2`. Tổn thất nằm ở cột `failures` và ở 2 case bị hạ cấp, nên phải đọc hai cột này cùng nhau.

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
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? `fallback_cases` = 0 vì agent dùng `try_call`, nhưng 2 case bị **agent tự hạ cấp**: `L3A_MOCK_025` (`get_shipment` hỏng hẳn → `SHIPMENT_SOURCE_UNAVAILABLE`) và `L3A_MOCK_081` (`get_policy("refund_sla")` hỏng hẳn → `POLICY_UNAVAILABLE`). Ở `fault=0` hai case này là `late_delivery_logistics` (hoàn 16,13 BRL tiền ship) và `refund_failed` (hoàn lại 99,34 BRL). Ở `fault=0.2` chúng thành `insufficient_evidence` / `needs_investigation`, confidence 0,3, không hoàn tiền, chỉ trích các ref đã thật sự nhận (1 và 2 ref). Nghĩa là kết luận sai nghiệp vụ nhưng không bịa: an toàn hơn đoán, và người vận hành sẽ xử lý lại. Vì bài chấm theo lần chạy cuối, mình chạy lại `final` với server không lỗi.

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

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
