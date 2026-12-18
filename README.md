# Agentic RAG - dự án học tập (không dùng framework)

Một hệ thống hỏi đáp tài liệu có **agent**: tự chọn đường đi (router), tự gọi công cụ (ReAct), chia nhỏ câu hỏi khó
(plan-and-execute), tự kiểm tra câu trả lời (critic). Toàn bộ vòng lặp agent viết tay, ~2.700 dòng Python (đã gồm comment), để bạn đọc
và hiểu từng bước. Khi đã hiểu, có thể chuyển sang LangGraph/LlamaIndex hoặc nâng lên multi-agent (xem `docs/UPGRADE_PATH.md`).

Dữ liệu mẫu là quy chế/học phí/ký túc xá của một "Trường Đại học Mẫu" (tài liệu bịa, chỉ để demo).

```
Câu hỏi ─► Guardrail ─► ROUTER ─┬─ direct ──► trả lời thẳng (chào hỏi)
                                ├─ clarify ─► hỏi lại người dùng
                                ├─ rag ─────► Advanced RAG cố định (hybrid → RRF → rerank → parent) → trả lời
                                ├─ agent ───► ReAct: [search_documents | get_student_record | calculate | date_math]
                                └─ plan ────► Planner → PlanExecutor (mỗi bước = 1 ReAct nhỏ, có replan) → Synthesizer
                                                              │
                  kiểm tra trích dẫn (miễn phí) ─► CRITIC (route agent/plan) ─► sửa tối đa 1 lần ─► Câu trả lời + nguồn
```

## 1. Yêu cầu & tương thích Python

- Python tối thiểu: **3.10** (`requires-python = ">=3.10"`). CI kiểm thử **3.10** và **3.12**; các phiên bản khác từ 3.10 trở lên chưa nằm trong matrix CI hiện tại.
- Docker dùng `python:3.10-slim`, một trong các phiên bản CI đang kiểm thử.
- Cài đặt dependency/dev: `python -m pip install -e ".[dev,api]"`; thêm `[gemini]`, `[anthropic]`, `[pg]` hoặc `[observability]` nếu cần provider, PostgreSQL hoặc Langfuse. `requirements.txt` là bộ cài tiện lợi cho môi trường demo của repo.

## 2. Chạy thử trong 2 phút (không cần API key)

```bash
pip install -r requirements.txt
export PYTHONPATH=src                      # Windows PowerShell: $env:PYTHONPATH="src"

python examples/offline_demo.py --scenario agent   # xem trace một lượt agent: gọi tool song song, tính ngày, critic
python examples/offline_demo.py --scenario plan    # xem plan-and-execute: 4 bước có phụ thuộc, tổng hợp
python -m pytest -q                                # PostgreSQL integration chạy khi đặt PG_TEST_DSN
```

Demo offline dùng **LLM giả có kịch bản**; retrieval, tool, router, planner, critic, guardrail là code thật.
Mục đích là để bạn nhìn thấy *luồng*, không phải đánh giá chất lượng LLM.

## 3. Chạy với LLM thật (Gemini free tier hoặc Claude)

```bash
cp .env.example .env        # điền GEMINI_API_KEY (hoặc ANTHROPIC_API_KEY + LLM_PROVIDER=anthropic)
pip install google-genai    # hoặc: pip install anthropic

python -m agentic_rag.cli ingest                       # nạp data/docs vào index
python -m agentic_rag.cli ask -v --user SV001 "Em muốn bảo lưu học kỳ bắt đầu 01/02/2027, hạn chót nộp đơn là ngày nào?"
python -m agentic_rag.cli chat --user SV001            # hội thoại nhiều lượt, có nhớ ngữ cảnh
python -m agentic_rag.cli serve                        # API: POST /chat, GET /health
```

Để chạy API, cấu hình `AUTH_SECRET`, `AUTH_ISSUER` và `AUTH_AUDIENCE` trong `.env` theo trusted issuer của bạn trước khi khởi động. Không có giá trị production mặc định trong repository.

### Chạy API với xác thực

API mặc định yêu cầu `Authorization: Bearer <JWT>`. Chỉ xác minh token HS256 do trusted issuer cấp; ứng dụng không có login/token issuance. Cần đặt `AUTH_SECRET` (tối thiểu 32 byte ngẫu nhiên), `AUTH_ISSUER` và `AUTH_AUDIENCE`; thiếu cấu hình sẽ khiến API từ chối khởi động/xác thực. Không dùng `X-User-Id` hay `API_KEY` để xác thực người dùng. Chế độ `AUTH_MODE=dev_header` chỉ hoạt động khi `APP_ENV=development` hoặc `test`; không dùng ngoài môi trường đó.

Sinh `AUTH_SECRET` bằng CSPRNG, không dùng password, passphrase hay chuỗi tự nghĩ. Có thể dùng Python chuẩn:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Đưa kết quả trực tiếp vào secret manager hoặc cấu hình môi trường triển khai; không commit vào repository và không ghi giá trị secret ra log.

Role được gán phía server qua `RBAC_ROLE_BINDINGS`, là JSON object ánh xạ JWT `sub` sang một hoặc nhiều role, ví dụ `{"SV001":["student"],"staff-01":["staff"]}`. Mặc định `{}` không cấp role nào; role/permission trong request hoặc JWT không được dùng để gán quyền. Các role hiện có: `student`, `staff`, `admin`. `student` có quyền thao tác trên tài nguyên của chính mình; `staff` chỉ có chat/tri thức và tiện ích; `admin` có các quyền RBAC hiện có nhưng vẫn không vượt qua ownership. Chỉ gán `admin` qua cấu hình server được bảo vệ.

Frontend demo nhận JWT thủ công trong ô token và chỉ giữ trong trang hiện tại; token không được lưu vào localStorage và bị xóa khi tải lại. Do chưa có IdP/login, phát hành, thu hồi và phân phối token là trách nhiệm của hệ thống trusted issuer bên ngoài.

Rate limiter hiện nhóm theo IP kết nối trực tiếp và bỏ qua `X-Forwarded-For`. Sau reverse proxy như Caddy, nhiều client có thể dùng chung bucket của proxy; state hiện cũng nằm trong từng process. Trước khi mở rộng production traffic cần cấu hình trusted proxy rõ ràng, chỉ lấy client IP qua proxy/hop được tin cậy, và dùng shared rate-limit state hoặc giới hạn tại gateway để tránh throttling chéo giữa người dùng. Không bật tin cậy `X-Forwarded-For` một cách tổng quát.

`-v` in trace từng bước (route → LLM → tool → plan → critic). Mỗi lượt cũng được lưu ở `runs/<trace_id>.jsonl`.
Câu thử: *"Học phí 16 tín chỉ ngành CNTT và ĐTVT khác nhau bao nhiêu, em có được học bổng không?"* (→ route `plan`),
*"Nộp đơn bảo lưu trước bao lâu?"* (→ `rag`), *"Em (SV002) có được bảo lưu không?"* (→ `agent`, SV002 đang bị kỷ luật cảnh cáo).

**Chất lượng retrieval:** mặc định `EMBEDDING_PROVIDER=hash` + `RERANKER=lexical` chạy offline nhưng ngữ nghĩa yếu.
Cho dữ liệu thật hãy dùng `EMBEDDING_PROVIDER=gemini` (hoặc `sentence-transformers` với BGE-M3) và `RERANKER=cross-encoder`
(`bge-reranker-v2-m3`), rồi ingest lại. Đổi embedder/số chiều mà quên ingest lại sẽ báo lỗi rõ ràng (`IndexMismatchError`).

PostgreSQL: `docker compose up -d`, đặt `VECTOR_STORE=pgvector`, `pip install "psycopg[binary]" pgvector`, ingest lại.
`EMBEDDING_DIM` phải ≤ 2000 thì HNSW mới index được (mặc định 768).

## 4. Nên đọc code theo thứ tự nào

| # | File | Học được gì |
|---|---|---|
| 1 | `retrieval/chunking.py` | Parent-child chunking, breadcrumb, metadata từ front matter |
| 2 | `retrieval/pipeline.py` | Hybrid (dense + BM25) → RRF → rerank → ngưỡng → gộp về parent |
| 3 | `tools/base.py`, `tools/builtin.py` | Tool = hàm + schema; kiểm tra tham số; xác nhận hành động ghi; RAG là *một tool* |
| 4 | `agent/react.py` | **Vòng lặp agent** (đọc kỹ `ReActAgent.run`): gọi tool song song, phát hiện lặp, ngân sách, ép kết thúc |
| 5 | `agent/router.py` | Chọn đường rẻ nhất; luật trước, LLM nhỏ sau; fallback an toàn |
| 6 | `agent/planner.py` | Kế hoạch có phụ thuộc, chạy theo lớp, replan khi bước thất bại, tổng hợp |
| 7 | `agent/critic.py`, `agent/evidence.py` | Kiểm tra trích dẫn bằng code + LLM critic + sửa |
| 8 | `agent/orchestrator.py` | Ghép tất cả lại trong một lượt hỏi |
| 9 | `agent/prompts.py` | Toàn bộ prompt ở một chỗ |

## 5. Những gì mình đã thêm ngoài yêu cầu (và vì sao)

- **Ngân sách chạy** (`guardrails.Budget`): giới hạn số lần gọi LLM/tool/token/thời gian. Agent không có nó có thể lặp đốt tiền.
- **Phát hiện vòng lặp**: gọi lại cùng tool + cùng tham số lần thứ 3 bị chặn; sau đó ép agent kết luận.
- **Trích dẫn kiểm chứng được**: mỗi đoạn tài liệu có id `[S1]`; code kiểm tra id có thật, xóa id bịa (`EvidenceStore`).
- **Không tìm thấy thì không bịa**: reranker có ngưỡng; không đoạn nào đạt ngưỡng → trả "không tìm thấy" *không gọi LLM sinh*.
- **Ràng buộc quyền truy cập ở code**: `get_student_record` không nhận mã sinh viên từ LLM, chỉ dùng `ctx.user_id` của phiên đăng nhập; tham số lạ bị loại.
- **Tool ghi cần xác nhận** (`submit_leave_request`, bật bằng `ENABLE_WRITE_TOOLS=true`, chỉ CLI): human-in-the-loop.
- **Chống prompt injection ở mức cơ bản**: nội dung tài liệu/tool bọc trong thẻ và coi là *dữ liệu*; gắn cờ mẫu câu lệnh khả nghi; không cho tài liệu tự đóng thẻ.
- **Tracing** (`observability.py`): mọi bước ghi ra JSONL. Không có trace thì gần như không debug được agent.
- **Đánh giá** (`evaluation.py`, `data/eval/`): đo retrieval riêng (Recall@k, MRR, tỷ lệ từ chối đúng câu ngoài phạm vi) và end-to-end (route, tool đã dùng, nội dung, số lần gọi LLM, token).
- **Retry/backoff** khi 429/5xx (free tier hay gặp); **adapter nhà cung cấp** để đổi Gemini ↔ Claude chỉ bằng biến môi trường.
- **Dấu vân tay index**: phát hiện lệch embedder/số chiều (lỗi dimension mismatch kinh điển).
- **Router/critic dùng model rẻ** (`FAST_MODEL`), planner/agent dùng model chính (`MAIN_MODEL`).

## 6. Cấu hình hay chỉnh (`.env`)

### Python / chạy local

| Biến / yêu cầu | Ý nghĩa |
|---|---|
| Python 3.10+ | Runtime được hỗ trợ; CI kiểm thử 3.10 và 3.12 |
| `pip install -r requirements.txt` | Cài dependency tối thiểu/dev theo repo hiện tại |

### Database / nguồn dữ liệu sinh viên

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `STUDENT_SOURCE` | `json` | `json` đọc `data/students.json`; `postgres` đọc bảng `students`/`leave_history` qua `StudentRepository` |
| `STUDENTS_PATH` | `data/students.json` | Đường dẫn JSON khi `STUDENT_SOURCE=json` |
| `DATABASE_URL` | `postgresql://postgres:postgres@localhost:5432/agentic_rag` | DSN PostgreSQL chung |
| `STUDENTS_DATABASE_URL` | rỗng | DSN ưu tiên cho dữ liệu sinh viên; nên dùng tài khoản read-only |

Luồng dữ liệu sinh viên: `Settings.STUDENT_SOURCE` -> `students.make_student_repo()` -> `tools.build_registry()` -> tool `get_student_record` -> repository (`JsonStudentRepo` hoặc `PgStudentRepo`) -> nguồn dữ liệu.

### Streaming Budget

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `MAX_LLM_CALLS` | `30` | Trần số lần gọi LLM trong một lượt hỏi |
| `MAX_TOOL_CALLS` | `16` | Trần số lần gọi tool trong một lượt hỏi |
| `MAX_TOTAL_TOKENS` | `80000` | Trần tổng token (input + output) trong một lượt hỏi |
| `TIMEOUT_S` | `120` | Trần thời gian xử lý một lượt hỏi |

Hành vi budget:
- Budget được tạo từ settings ở đầu mỗi lượt hỏi và truyền qua `TracedLLM` + `ToolContext`.
- Non-streaming: ghi usage thực tế từ `resp.usage`; nếu provider không trả token usage, ước lượng từ độ dài prompt/response và đánh dấu `usage_estimated=true`.
- Streaming: usage không có sẵn ở mọi provider; số token được **ước lượng** (`estimated=True`) từ nội dung đã nhận và cộng vào budget khi stream kết thúc hoặc gặp lỗi/hủy.
- Số lần gọi tính cả retry mà adapter báo lại; usage gom từ JSON repair không được tính trùng.
- `TIMEOUT_S` được kiểm tra trước mỗi lời gọi và giữa các chunk của stream. Python đồng bộ không thể ngắt một lời gọi provider bị treo khi provider chưa trả về/chưa phát chunk; cấu hình timeout mạng của provider cũng cần đặt phù hợp.

### Trace / Privacy

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `TRACE_CONTENT` | `0` | Tắt mặc định. Khi `1`, mới cho phép ghi/gửi nội dung trace (vẫn redact dữ liệu nhạy cảm) |
| `TRACE_LLM_IO` | `0` | Khi `1` và `TRACE_CONTENT=1`, mới ghi prompt/response LLM. Mặc định tắt |
| `LANGFUSE_*` | rỗng | Chỉ bật gửi trace lên Langfuse khi cấu hình hợp lệ; payload được sanitize/redact |

Mặc định privacy-safe: trace JSONL và span Langfuse chỉ giữ metadata vận hành, không giữ prompt/câu hỏi/câu trả lời/tham số hay kết quả tool. Định danh user/session gửi Langfuse ở dạng mã giả ổn định. `TRACE_CONTENT=1` bật ghi nội dung sau khi redact các mẫu như student ID, email, số điện thoại, bearer/API token và trường password/secret; `TRACE_LLM_IO=1` riêng để bật prompt/response LLM khi `TRACE_CONTENT=1`. Tắt cả hai theo mặc định. Không đưa secret từ `.env` vào trace/log/docs.

### Cấu hình khác

| Biến | Ý nghĩa |
|---|---|
| `CRITIC_MODE` | `auto` (chỉ route agent/plan), `always`, `off` |
| `PARALLEL_STEPS` | chạy song song các bước plan độc lập (mặc định tắt vì rate limit free tier) |
| `K_FINAL`, `RERANK_THRESHOLD`, `CHILD_MAX_CHARS` | tinh chỉnh retrieval (chỉnh bằng golden set, mỗi lần một biến) |
| `TODAY` | ép ngày hiện tại cho demo/test hạn chót |

## 7. Thêm một công cụ mới (ví dụ)

```python
# tools/builtin.py
def make_gpa_tool() -> Tool:
    def run(args, ctx): return f"GPA tích lũy dự kiến: {args['current'] + 0.1:.2f}"
    return Tool("estimate_gpa", "Ước tính GPA ... (nói rõ KHI NÀO dùng và KHI NÀO KHÔNG dùng)",
                {"type": "object", "properties": {"current": {"type": "number"}}, "required": ["current"]},
                run, tags=("calc",))
# rồi đăng ký trong build_registry(): reg.register(make_gpa_tool())
```
Mô tả tool chính là "prompt" của tool: agent chọn tool dựa vào nó. Thêm một test trong `tests/test_tools.py`.

## 8. Đã kiểm tra gì, chưa kiểm tra gì (đọc kỹ)

**Kiểm thử:** chạy `python -m pytest -q`; kết quả của lần xác minh M0 gần nhất được ghi trong
[`docs/implementation/m0-foundation-stabilization.md`](docs/implementation/m0-foundation-stabilization.md). PostgreSQL tests cần một database thử nghiệm riêng qua `PG_TEST_DSN`.

**CHƯA kiểm tra:**
- **Gọi API thật của Gemini/Claude** (môi trường dựng project không có key/mạng tới API). Adapter đã được kiểm tra phần chuyển đổi
  dữ liệu bằng SDK thật nhưng chưa nhận phản hồi thật. Tên model mặc định có thể đã cũ: sửa `MAIN_MODEL`/`FAST_MODEL`.
- **Prompt với LLM thật**: router/planner/critic được viết cẩn thận và có fallback khi JSON hỏng, nhưng chắc chắn cần chỉnh sau
  khi chạy thật. Hãy chạy `eval-e2e` và đọc trace.
- `GeminiEmbedder`, `SentenceTransformerEmbedder`, `CrossEncoderReranker` (cần key hoặc tải model).
- Chỉ số Recall/MRR = 1.00 trên `data/eval/retrieval.jsonl` **không chứng minh chất lượng thực tế**: bộ 12 câu này do mình viết cùng với
  corpus nhỏ. Hãy tự tạo golden set 30-100 câu từ tài liệu của bạn.

**Giới hạn đã biết (bản học tập):** chỉ ingest `.md/.txt` (PDF: dùng Docling/Unstructured rồi xuất markdown); session mặc định lưu trong RAM;
`user_id` ở API lấy từ header (bản triển khai thật cần xác thực danh tính); phát hiện injection chỉ là heuristic. `TIMEOUT_S` phát hiện quá hạn ở ranh giới lời gọi/chunk nhưng không thể ngắt một lời gọi đồng bộ đang chờ provider phản hồi.

## 9. Lộ trình gợi ý

1. Chạy `eval-retrieval`, thay corpus mẫu bằng tài liệu của bạn, viết golden set riêng.
2. Chạy với Gemini, đọc trace, chỉnh `prompts.py` theo lỗi thấy được.
3. Chuyển sang `EMBEDDING_PROVIDER=gemini|sentence-transformers` + `RERANKER=cross-encoder`, so điểm với baseline.
4. Thêm LLM-as-judge vào `eval-e2e`, theo dõi chi phí/độ trễ mỗi route.
5. Nâng cấp multi-agent hoặc chuyển sang framework: xem `docs/UPGRADE_PATH.md`.

## 10. Dữ liệu sinh viên trong PostgreSQL

Mặc định `get_student_record` đọc `data/students.json`. Để đọc từ PostgreSQL:

```bash
python -m agentic_rag.cli load-students      # áp dụng db/schema.sql rồi nạp students.json (chạy lại nhiều lần an toàn)
# .env:  STUDENT_SOURCE=postgres
```

- Bảng `students` + `leave_history` (tổng số học kỳ bảo lưu được **đếm**, không lưu trùng).
- Tool chỉ biết giao diện `StudentRepository.get(student_id)` (`students.py`): đổi nguồn không phải sửa tool hay agent.
- **Nên** tạo tài khoản chỉ-đọc cho agent: `db/readonly_role.sql`, rồi đặt `STUDENTS_DATABASE_URL`.
- Thực tế dữ liệu sinh viên thường nằm trong hệ thống của trường: viết thêm một lớp repo gọi API/DB đó (cùng giao diện `get`).
