# Bài nâng cao (bonus) · Day 24

Cài thêm: `python -m pip install -e ".[dev,advanced]"`. Mọi lệnh chạy từ thư mục gốc fork, sau khi
đã có `outputs/` và `traces/` (chạy `day24 run --note "final"` trước).

## Bài 1 · MCP Apps: `case-review` (thư mục `advanced/case_review/`)

| File | Nội dung |
|---|---|
| `server.py` | MCP server `case-review` (chỉ đọc `outputs/`, `traces/`; chỉ ghi `review/flags.jsonl`). Tool `review_case` (gắn `ui://case-review/review.html`), `flag_case` (`visibility=["app"]`, idempotent), `list_cases`, `list_flagged` |
| `review.html` | UI tự chứa (không CDN): JSON-RPC qua `postMessage` (`ui/initialize`, `initialized`, `tool-input`, `tool-result`, `tools/call`, `size-changed`), chỉ nhận message từ `window.parent`, render bằng `textContent` |
| `demo_host.py` | Host tối giản để demo: iframe `sandbox="allow-scripts"`, trả lời `ui/initialize`, đẩy kết quả tool, chuyển `tools/call` của UI tới server qua MCP client in-process |
| `screenshots/` | Ảnh demo: duyệt 3 case (`L3A_MOCK_094`, `007`, `005`) và đánh dấu `005` |

Chạy:

```sh
python -m advanced.case_review.server --root .              # MCP server qua stdio cho host thật
python -m advanced.case_review.demo_host --root . --port 8765   # mở http://127.0.0.1:8765
python -m pytest -q advanced/tests/test_case_review.py      # test client in-process
```

Test (`from mcp import Client`, `async with Client(server)`) kiểm: `_meta.ui.resourceUri` và
`visibility=["app"]`; resource có MIME `text/html;profile=mcp-app`; `review_case` phát hiện ref
không có `tool_result_consumed` (kể cả ref chỉ được dùng ở case khác); `../secrets` và case_id sai
dạng bị từ chối; `flag_case` gọi 2 lần chỉ ghi 1 dòng và không đổi `outputs/`.

## Bài 2 · AG-UI: timeline điều tra + chat (thư mục `advanced/agui/`)

| File | Nội dung |
|---|---|
| `app.py` | Backend Starlette. `POST /agent` nhận `RunAgentInput`, trả SSE (`ag_ui.encoder.EventEncoder`). Có `case_id` (trong tin nhắn hoặc `forwardedProps.case_id`) thì chạy **chính** `solve_case` của bài; không có thì trả lời chat từ output đã có trong cùng `threadId` |
| `observers.py` | `ObservingGateway` (cùng `call`/`try_call` với `ResilientGateway`) → `TOOL_CALL_START/ARGS/END/RESULT`, kết quả chỉ gồm `evidence_ref`, `domain`, `found`, `attempts`. `ObservingTrace` ghi `traces/agui-trace.jsonl` (tách khỏi trace nộp bài) và đẩy `STEP_STARTED/FINISHED` + `STATE_DELTA add /timeline/-` |
| `chat.py` | Trả lời theo luật (không LLM), chỉ đọc output: tiền hoàn, bên chịu trách nhiệm, evidence, xung đột, kết luận |
| `index.html` | Frontend thuần: tự parse SSE từ `fetch` (`ReadableStream`), tự áp JSON Patch, 2 khung timeline + chat; tool call bị retry được tô vàng (`⟳ n retry`) |
| `screenshots/` | Demo với `--fault-rate 0.05` |

Chạy:

```sh
day24 mock-server --fault-rate 0.05                 # terminal 1
python -m advanced.agui.app --root . --port 8770     # terminal 2, mở http://127.0.0.1:8770
python -m pytest -q advanced/tests/test_agui.py      # test thứ tự event, state, chat, RUN_ERROR
```

Sau demo nhớ khởi động lại `day24 mock-server` không `--fault-rate`. AG-UI không ghi `outputs/`
hay `traces/trace.jsonl`, nên không ảnh hưởng bài nộp.
