# M0 – Foundation Stabilization

## Trạng thái

- **Task ID:** M0-001 đến M0-006.
- **Kết quả hiện tại:** **M0 IN REVIEW** sau final read-only review; phát hiện retry/fallback có thể thực hiện thêm provider attempts sau lần preflight, vượt `MAX_LLM_CALLS`. Không bắt đầu M1.
- **Repository:** `C:\Users\Admin\PycharmProjects\agentic-rag`, branch `main`.
- **Working Agreement:** không tìm thấy file có tên “PROJECT WORKING AGREEMENT” trong repository. Thực hiện theo 7 bước và các nguyên tắc bạn đã gửi trong cuộc trò chuyện.
- **Bảo toàn thay đổi:** worktree đã có nhiều thay đổi trước khi bắt đầu task. Không reset, revert, commit hay ghi đè hàng loạt. Các file ngoài phạm vi M0 được giữ nguyên.

## Kiến trúc và phạm vi

Ứng dụng là Python modular monolith. `Settings` cấu hình runtime; `factory.py` lắp ráp LLM, retrieval pipeline và tool registry; `AgenticRAG` điều phối request, tạo `Budget`/`Tracer`; `TracedLLM` bọc lời gọi model; `ToolRegistry` thực thi tool. `get_student_record` đọc qua `StudentRepository`, còn `Tracer` ghi trace JSONL và tùy chọn gửi span tới Langfuse.

```mermaid
flowchart LR
  S[Settings] --> F[Factory / build_app]
  F --> R[Tool Registry]
  R --> T[Student Tool]
  T --> SR[StudentRepository]
  SR --> J[JSON]
  SR --> P[PostgreSQL]
  Q[Request] --> A[AgenticRAG]
  A --> B[Budget]
  A --> TL[TracedLLM]
  TL --> L[LLM provider]
  A --> TR[Tracer]
  TR --> JL[JSONL]
  TR --> LF[Langfuse, optional]
```

## M0-001 – Python compatibility

1. **Hiểu module/vấn đề:** `imp` là API cũ, bị loại khỏi Python hiện đại. Import không được sử dụng cũng có thể làm module production không import được trên runtime mới.
2. **Input/output/luồng:** Python version và dependencies → cài package/import source → CI và Docker chạy runtime tương ứng.
3. **File:** `pyproject.toml`, `.github/workflows/ci.yml`, `Dockerfile`, `requirements.txt`, `src/agentic_rag/llm/base.py`, `src/agentic_rag/retry.py`, `tests/test_m0_foundation.py`.
4. **Thiết kế:** giữ Python tối thiểu 3.10; duy trì CI matrix 3.10/3.12 và Docker 3.10. `imp` ở `llm/base.py` và `retry.py` không được dùng nên bỏ import, không thay bằng shim hay API khác. Dependency không cần thay đổi để xử lý `imp`.
5. **Triển khai:** hai import cũ đã được loại bỏ; usage aggregation có thêm provenance để không charge trùng các response đã được `TracedLLM` charge. `pyproject.toml` tiếp tục khai báo `requires-python >=3.10`; CI/Docker đã thống nhất với Python 3.10+.
6. **Test:** `test_no_legacy_imp_imports_in_source` quét production package và import trực tiếp `llm.base`/`retry`. `rg` trên `src/agentic_rag` không tìm thấy import hoặc sử dụng module `imp`.
7. **Acceptance:** **PASS**. Python tối thiểu, CI matrix và Docker được đối chiếu; không có shim. Python 3.10.0 là runtime chạy test tại chỗ; CI 3.12 được cấu hình nhưng không chạy GitHub Actions trong phiên này.

## M0-002 – Student Repository Integration

1. **Hiểu module/vấn đề:** tool hồ sơ sinh viên phải dùng nguồn được cấu hình. Nếu tool đọc JSON trực tiếp thì `STUDENT_SOURCE=postgres` không có tác dụng và có nguy cơ trả dữ liệu sai nguồn.
2. **Input/output/luồng:** `Settings.student_source`, `students_path`, DSN → `build_app` → `build_registry` → `make_student_tool(repo)` → `repo.get(ctx.user_id)` → bản ghi JSON hoặc PostgreSQL → lọc fields và trả JSON cho agent. Thành công trả bản ghi; thiếu session user/không thấy sinh viên trả `ToolResult` thất bại. Lỗi kết nối PostgreSQL đã cấu hình được truyền lên, không đổi nguồn ngầm sang JSON.
3. **File:** `src/agentic_rag/config.py`, `src/agentic_rag/factory.py`, `src/agentic_rag/tools/builtin.py`, `src/agentic_rag/tools/base.py`, `src/agentic_rag/students.py`, `tests/test_students_db.py`.
4. **Thiết kế:** tool chỉ phụ thuộc interface `get(student_id)`; factory chọn repository qua `make_student_repo(settings)`. Giữ quyền lấy student ID từ `ctx.user_id`, không nhận ID do model tự chọn. PostgreSQL integration dùng server thật, không dùng mock repository để khẳng định tích hợp DB.
5. **Triển khai:** `build_registry` dựng JSON/PG repository theo `STUDENT_SOURCE`; tool sao chép record trước khi lọc fields. Khi PostgreSQL được cấu hình, lỗi hạ tầng trong tool sinh viên được raise thay vì biến thành lỗi tool thông thường có thể che lỗi nguồn.
6. **Test:** test dùng cùng ID `SV001` nhưng JSON GPA `3.0` và PostgreSQL GPA `3.8`, gọi qua `build_registry` và tool. Các test khác kiểm tra chọn JSON/PG, truy cập theo session user và không fallback khi PostgreSQL không sẵn sàng.
7. **Acceptance:** **PASS**. Test PostgreSQL chạy trên cluster PostgreSQL 16 mới, riêng biệt, database `agentic_rag` tại `127.0.0.1:55441`; không dùng các PostgreSQL process có sẵn.

## M0-003 – Streaming Budget

1. **Hiểu module/vấn đề:** mỗi request cần giới hạn số call, token và thời gian. Provider có thể thiếu usage trong response hoặc streaming; nếu đó không được ghi nhận thì ngân sách bị thấp hơn mức dùng thật.
2. **Input/output/luồng:** `MAX_LLM_CALLS`, `MAX_TOTAL_TOKENS`, `TIMEOUT_S` → `Budget.from_settings` → `TracedLLM` → provider. Non-streaming dùng provider usage; nếu cả input/output token bằng 0 thì ước lượng từ ký tự. Streaming ước lượng input/output đã thấy, charge cả khi exception hoặc generator bị đóng. `Answer.usage` dùng thống kê tracer và cờ `usage_estimated`.
3. **File:** `src/agentic_rag/agent/guardrails.py`, `src/agentic_rag/llm/base.py`, `src/agentic_rag/llm/traced.py`, `src/agentic_rag/agent/orchestrator.py`, `tests/test_m0_foundation.py`, `tests/test_streaming.py`.
4. **Thiết kế:** usage provider giữ nguyên khi có; estimate chỉ dùng khi provider không có token count hoặc stream không cung cấp usage. Estimate tính nội dung, tool-call arguments và output; gắn cờ estimate và giữ dấu usage đã charge khi tổng hợp JSON repair để không đếm trùng. Từ chối LLM call mới khi giới hạn LLM/token/time đã cạn; stream kiểm tra deadline và projected token giữa các chunk. Nếu chỉ hết tool budget, vẫn cho phép tổng hợp không dùng tool.
5. **Triển khai:** `Budget.charge_llm` tính số lần thử được báo bởi usage; `TracedLLM` charge chat/stream, estimate usage thiếu và lưu usage vào trace; stream charge partial usage trong `finally`. ReAct và Plan trả về kết quả đã thu thập thay vì gọi LLM vượt trần.
6. **Test:** kiểm tra usage thực tế, provider thiếu usage, không double-charge, giới hạn call/token, deadline hết trước call, stream timeout sau chunk, stream setup exception/exception giữa stream/cancellation, ReAct không vượt call budget và Plan không gọi synthesis khi LLM budget cạn.
7. **Acceptance lần triển khai:** **PASS có giới hạn đã biết**. Final acceptance review phát hiện thêm retry/fallback và token-budget gaps; xem mục “Final Acceptance Review”.

## M0-004 – Trace Privacy

1. **Hiểu module/vấn đề:** trace có thể chứa câu hỏi, prompt, kết quả tool, dữ liệu sinh viên, error detail và định danh. Chỉ tắt input/output Langfuse là chưa đủ nếu event JSONL vẫn giữ raw content.
2. **Input/output/luồng:** sự kiện từ agent/tool/LLM → `Tracer.event` → sanitize/redact → event cục bộ và Langfuse span → `Tracer.flush` ghi JSONL/flush Langfuse. `TRACE_CONTENT` và `TRACE_LLM_IO` điều khiển nội dung; mặc định cả hai tắt.
3. **File:** `src/agentic_rag/observability.py`, `src/agentic_rag/llm/traced.py`, `tests/test_m0_foundation.py`, `tests/test_trace_enrichment.py`, `tests/test_traced_llm.py`.
4. **Thiết kế:** khi content tracing tắt, loại trường nội dung khỏi cả event cục bộ/JSONL và span; giữ metric và loại lỗi, bỏ error detail. Redact student ID, email, phone, credential pattern và trường ID nhạy cảm khi nội dung được opt-in. User/session ID gửi Langfuse ở dạng pseudonym ổn định để vẫn hỗ trợ grouping.
5. **Triển khai:** content keys được loại trước khi lưu event; `set_meta` chỉ gửi metadata đã allowlist và số lượng warning thay vì warning text; identity được pseudonym hóa.
6. **Test:** kiểm tra JSONL không có câu hỏi, prompt, output, kết quả tool, student ID hoặc error detail thông thường khi mặc định off; kiểm tra metadata Langfuse không chứa raw warning/user/session ID; kiểm tra opt-in redact student ID và pattern nhạy cảm.
7. **Acceptance:** **PASS** cho mặc định off và redaction đã định nghĩa. Opt-in tracing vẫn có thể lưu nội dung không khớp pattern redact; chỉ bật ở môi trường có kiểm soát.

## M0-005 – Regression Testing

1. **Hiểu module/vấn đề:** các kết quả audit cũ chưa đủ để kết luận trạng thái source hiện tại; baseline ban đầu chạy không có PostgreSQL DSN.
2. **Input/output/luồng:** source/dependencies hiện hành → test đơn vị → test PostgreSQL/pgvector trên DB cô lập → full suite → phân loại pass/fail/skip.
3. **File:** `tests/test_m0_foundation.py`, `tests/test_students_db.py`, `tests/test_fast_steps.py`, `tests/test_trace_enrichment.py`, cùng các test suite hiện có và `.github/workflows/ci.yml`.
4. **Thiết kế:** không dùng shim/stub để thay runtime; chạy Python 3.10 thật. PostgreSQL tests có fixture xóa bảng, vì vậy DSN chỉ trỏ tới cluster mới tạo riêng cho test. Docker daemon không sẵn sàng; dùng PostgreSQL 16 cục bộ với pgvector.
5. **Triển khai:** bổ sung regression cho import `imp`, usage missing/estimated, double-charge, budget exhaustion/timeout/stream exception/cancellation, source JSON vs PostgreSQL và privacy mặc định. Test kiểm tra payload cần bật `TRACE_CONTENT=1` rõ ràng.
6. **Test:**

   | Lệnh/đợt chạy | Expected | Actual |
   |---|---|---|
   | Baseline liên quan, không có `PG_TEST_DSN` | PG tests skipped; nhận diện baseline | **42 passed, 7 skipped**, 182.39s |
   | M0/trace liên quan sau sửa, không có DSN | unit/trace pass, PG skipped | **39 passed, 7 skipped**, 63.11s |
   | Failing regression sau khi bật content opt-in cho test payload | test payload + privacy pass | **20 passed**, 0.87s |
   | Budget/ReAct/Plan/trace liên quan sau sửa fallback exhaustion | regression liên quan pass | **38 passed**, 1.08s |
   | M0 budget/privacy/ReAct tests cuối | regression liên quan pass | **34 passed**, 1.31s |
   | Full suite đầu tiên trên DB cô lập | phát hiện regression còn lại | **144 passed, 1 skipped, 1 failed**; failure do test fast_steps kỳ vọng content trong default trace |
   | Full suite sau khi sửa test opt-in | kiểm tra regression toàn repo | **145 passed, 1 skipped**, 18.89s |
   | Full suite cuối sau sửa fallback exhaustion/privacy redaction/stream setup | tất cả test phù hợp pass | **148 passed, 1 skipped**, 16.05s |

   Lệnh full suite cuối:

   ```powershell
   $env:PYTHONPATH='src'
   $env:PG_TEST_DSN='postgresql://postgres@127.0.0.1:55441/agentic_rag'
   $env:LLM_RPM='0'
   $env:PGCONNECT_TIMEOUT='2'
   python -m pytest -q --durations=20
   ```

   `LLM_RPM=0` bỏ giới hạn tốc độ của LLM trong các test giả; `PGCONNECT_TIMEOUT=2` giới hạn test kết nối tới cổng không hoạt động. Không có API key/provider thật trong lệnh. Một test Anthropic bị **SKIPPED** do package `anthropic` không được cài; adapter Gemini chạy. Python 3.12 chưa có trên máy để chạy cục bộ; matrix CI đã khai báo 3.10/3.12 nhưng CI remote không được kích hoạt từ phiên này.

7. **Acceptance:** **PASS** trên môi trường hiện có. Không có shim; DB tests chạy với PostgreSQL/pgvector thật. Failure ở lần full suite đầu được sửa bằng cách làm test payload bật content opt-in tường minh; full suite chạy lại đạt.

## M0-006 – Configuration & Documentation

1. **Hiểu module/vấn đề:** cài đặt/version/config docs phải khớp với manifest, CI, Docker và hành vi thật của source; không ghi secret.
2. **Input/output/luồng:** `pyproject.toml`/`requirements.txt`/CI/Docker/config source → hướng dẫn cài đặt, DB, budget, trace privacy trong README và `.env.example`.
3. **File:** `README.md`, `pyproject.toml`, `.env.example`, `.github/workflows/ci.yml`, `Dockerfile`, `docs/implementation/m0-foundation-stabilization.md`.
4. **Thiết kế:** giữ dependency hiện có; thêm optional extra `observability` trỏ tới Langfuse đã có trong `requirements.txt`, không bổ sung package mới. Ghi rõ Python tối thiểu và matrix kiểm thử riêng biệt.
5. **Triển khai:** README cập nhật Python matrix, cài extras, PostgreSQL DSN mặc định của `Settings`, luồng StudentRepository, hành vi usage/timeout, trace defaults và giới hạn timeout synchronous. Không đưa nội dung `.env`/credentials vào báo cáo.
6. **Test:** đối chiếu trực tiếp manifest, `.github/workflows/ci.yml`, Dockerfile, Settings và code budget/trace; kiểm tra `git diff --check`.
7. **Acceptance:** **PASS**. Tài liệu nêu Python tối thiểu 3.10, CI 3.10/3.12, Docker 3.10; các config khớp hành vi đã xác minh.

## Acceptance Checklist

| Tiêu chí | Kết quả | Bằng chứng |
|---|---|---|
| Python version được hỗ trợ thống nhất | **PASS** | `requires-python >=3.10`; CI 3.10/3.12; Docker 3.10-slim |
| Không có `imp` trên production path | **PASS** | source scan rỗng; regression import `llm.base` và `retry` |
| Student Tool đọc đúng nguồn cấu hình | **PASS** | JSON GPA 3.0 và PG GPA 3.8 cùng `SV001`; test qua Tool Registry |
| Streaming Budget được kiểm soát | **IN REVIEW** | accounting và preflight cho logical calls có test; retry/fallback không được budget preflight từng provider attempt; không cap output theo token còn lại |
| Trace privacy có mặc định an toàn | **PASS** | content omitted mặc định ở JSONL và Langfuse; hash identity; ID/credential redaction tests |
| Regression tests hợp lệ | **PASS** | full suite cuối 148 passed, 1 skipped trong 16.05s trên Python 3.10 và DB cô lập |
| Documentation khớp source | **IN REVIEW** | README nêu minimum và CI matrix; final review xác nhận local test 3.10.0 nhưng không có bằng chứng CI 3.12 PASS; chỉ báo cáo này được phép cập nhật trong review |

## Known Limitations

- `TIMEOUT_S` được kiểm tra trước call và giữa các chunk; synchronous network request không thể bị ngắt nếu provider chưa trả về. Cần transport timeout ở provider client.
- Ước lượng token dựa trên ký tự và `CHARS_PER_TOKEN`, không thay cho tokenizer/model usage chính xác. Usage được đánh dấu estimated.
- Retry/fallback attempts được tính sau chuỗi provider call; chưa dừng retry khi phần ngân sách còn lại hết. Fallback có thể làm bộ đếm chỉ thấy retry cuối, không thấy đầy đủ primary + fallback attempts.
- `MAX_TOTAL_TOKENS` không được dùng để giảm `max_output_tokens` theo phần ngân sách còn lại. Non-streaming có thể vượt trần trong một provider response; stream nhận chunk trước khi kiểm tra, và chunk làm vượt ngưỡng chưa được cộng vào estimate vì exception phát sinh trước khi tăng `out_chars`.
- Khi `ONLINE_EVAL_RATE>0`, background evaluation dùng `_base_llm` không bọc budget request; mặc định rate bằng 0 nên không chạy theo mặc định.
- Opt-in `TRACE_CONTENT=1` vẫn có thể lưu nội dung không khớp regex redact; cần dùng có kiểm soát.
- Python 3.12 được khai báo trong CI nhưng không chạy trong phiên này vì máy không có Python 3.12. Test đầy đủ cục bộ chạy trên Python 3.10.0.
- Test thật với Gemini/Anthropic API không chạy; test Anthropic được skip do SDK chưa cài. Docker daemon không chạy; PostgreSQL tests dùng PostgreSQL 16/pgvector cục bộ cô lập.
- Worktree có nhiều thay đổi chưa commit từ trước task. Không commit và không xử lý những thay đổi ngoài M0.

## Final Acceptance Review – Read-only

Review này chỉ đọc source, tests, Git state và test evidence đã có; **không chạy test, migration, hoặc thao tác destructive**. Không đọc `.env`. `git diff --check` trả exit 0; các dòng warning chỉ nói về chuyển LF/CRLF. Branch `main`; không có file staged.

### 1. Git scope verification

- `git status --short`: **21 tracked paths modified**, cùng **42 untracked leaf paths** (Git status gom một số thư mục thành một dòng).
- `git diff --stat`: **21 files changed, 1,178 insertions(+), 232 deletions(-)**; untracked content không nằm trong stat này.
- Không có commit mới. Worktree không được làm sạch vì nhiều nội dung đã tồn tại trước lần review.
- Trong review này không có xóa/di chuyển/revert/reset/migration. PostgreSQL cluster phục vụ test M0 trước đó là database mới, cô lập, server đã dừng và data directory được giữ nguyên.

#### Phân loại theo scope và hunk

| Nhóm | Paths/hunks | Nhận định |
|---|---|---|
| **M0** | `pyproject.toml` optional extra `observability`; README các phần Python/Database/Budget/Privacy; `guardrails.py` charge provenance và `llm_exhausted`; `react.py` không gọi LLM quá trần khi force-finish; `planner.py` synthesis fallback khi LLM budget hết; `llm/base.py` usage provenance; `llm/traced.py` actual/estimated accounting, preflight, stream-finally; `observability.py` default-off/redaction; `retry.py` bỏ `imp`; `tools/builtin.py` StudentRepository; hunk PostgreSQL trong `tools/base.py`; M0 test hunks và báo cáo này | Các hunk này map trực tiếp vào compatibility, Student Repository, Budget, Privacy và regression. Nhiều hunk đã có trong worktree trước final review; không quy tác giả nếu không có baseline/commit. |
| **Supporting changes** | `orchestrator.py`: `_bind`/Budget/Tracer/usage-summary hunk; `.github/workflows/ci.yml`; `pricing.py`, `trace_view.py`, `fallback.py`; `tests/test_trace_enrichment.py`, `test_traced_llm.py` và test M0; phần cấu hình liên quan trong `.env.example` | Hỗ trợ M0. Các file này phần lớn đã tồn tại dưới dạng dirty/untracked trước final review. |
| **Existing out-of-scope changes** | `orchestrator.py`: cache lookup/store, online evaluation scheduling, session summarization, cache path; `planner.py`: `fast_steps` path; `app.py`: CORS/rate limit/API key/write-action confirmation endpoints; `tools/base.py`: callback `bool | str` cho write confirmation; `memory.py`: session store; `frontend/index.html`; `cli.py`; `evaluation.py`; `deploy/`; benchmark/ab-test/eval features | Phân loại theo từng hunk: chỉ phần Budget binding trong `orchestrator.py` và synth-budget trong `planner.py` là M0; các hunk còn lại là tính năng khác. Không đánh giá nghiệm thu các tính năng này trong M0. |
| **Unknown-origin changes** | Các thay đổi đã có ở lần status đầu của M0 và các file untracked như `APPLY*.md`, `ENV_FOR_EXPERIMENTS.md`, `test_req.json`, `.idea/vcs.xml`, `data/eval/rag_eval.jsonl`, `skills/`, cùng các source/test extension không nêu trên | Không có lịch sử commit để xác định ai tạo hoặc mục tiêu cuối. Một số có vẻ hỗ trợ eval/ops, nhưng được giữ là unknown-origin; không sửa/xóa. `.env.example` là file mixed pre-existing; không mở nội dung trong review này. |
| **Generated artifacts** | `.pytest_cache` chứa **149 node IDs**, khớp 148 pass + 1 skip; PostgreSQL test cluster trong `%TEMP%` từ lượt test trước, server stopped và data còn nguyên | Không có generated artifact mới xuất hiện trong `git status`. Cache/temp artifacts không thuộc tracked diff. |

### 2. Budget verification

| LLM path | Accounting | Preflight enforcement | Output token cap |
|---|---|---|---|
| Router | `complete_json` gọi qua `TracedLLM`; mỗi response được charge; malformed JSON có thể gọi repair thêm lần nữa | Có trước mỗi logical chat call qua `TracedLLM.llm_exhausted()` | `max_tokens=400`, không giảm theo `MAX_TOTAL_TOKENS` còn lại |
| Direct | Chat/stream qua bound `TracedLLM`; actual usage hoặc estimate khi thiếu | Có trước logical chat/stream call | `settings.max_output_tokens`, không cap theo remaining |
| RAG | Chat/stream qua bound `TracedLLM`; stream estimate tính nội dung prompt hiện thấy | Có trước logical call; stream kiểm tra projected budget sau khi provider trả chunk | `settings.max_output_tokens`, không cap theo remaining |
| ReAct | Mỗi `chat` qua `TracedLLM`; tool calls charge riêng; ReAct force-finish trả observations khi LLM budget đã cạn | Có trong vòng ReAct và tại wrapper | `settings.max_output_tokens`, không cap theo remaining |
| Planner / PlanExecutor | `make_plan`/`replan` dùng `complete_json`; aggregation provenance ngăn charge trùng; synth qua wrapper; fast step cũng dùng `ex.llm` | Có tại từng logical call; PlanExecutor kiểm tra budget giữa các bước | Planner/replan `900`; step/synth `settings.max_output_tokens`; không cap theo remaining |
| Critic | Review qua `complete_json`, revise qua `chat`; mỗi call qua wrapper | Có; critic review còn tránh gọi khi `budget.exhausted()` | Review `600`; revise `settings.max_output_tokens`; không cap theo remaining |
| Retry / fallback | `LLMClient.chat` retry tối đa 4 attempt. Wrapper đọc `last_retry_count` sau chuỗi và charge; fallback lồng thêm một chuỗi `chat`. Nếu fallback thành công, retry counter thường phản ánh chuỗi fallback cuối, không phải tổng primary + fallback | **Không có preflight cho từng attempt**; preflight chỉ trước khi gọi outer `TracedLLM`. Vì vậy retry/fallback có thể vượt `MAX_LLM_CALLS` trước khi accounting cập nhật | Cùng max token được truyền cho mỗi attempt; không cap theo phần tổng token còn lại |
| Summarization | `maybe_summarize` nhận `self.llm` đã bind nên chat được trace/charge; exception budget được bắt và chuyển sang extractive fallback | Có qua wrapper | `400`, không cap theo remaining |
| Online evaluation | Opt-in background path (`ONLINE_EVAL_RATE>0`) lấy `_base_llm` không bọc `TracedLLM`, và có thể gọi judge tối đa 3 lần | **Không thuộc request Budget**; mặc định `ONLINE_EVAL_RATE=0` | Judge dùng max mặc định của đường gọi; không gắn request token budget |

**Accounting:** `complete_json` tổng hợp các response đã charge; `Usage.add` giữ provenance và `Budget.charge_llm` bỏ qua aggregate đã charge, regression `test_aggregated_json_usage_does_not_double_charge_traced_calls` bao phủ trường hợp này. Retry count chỉ được biết sau chuỗi gọi, không biến thành enforcement giữa attempts.

**Output Token Cap:** adapter dùng `max_output_tokens` (Gemini) hoặc `max_tokens` (Anthropic) từ từng call path. Đây là trần từng lần gọi; không có phép `min(max_output_tokens, remaining_tokens)` trong Budget.

**Streaming usage/cancellation:** wrapper đánh dấu `estimated=True` và `finally` charge khi stream đã được consume/đóng sau khi bắt đầu. Khi một chunk nhận được làm projected total chạm/vượt trần, wrapper raise trước khi cộng chunk đó vào `out_chars`; provider đã sinh chunk nhưng usage estimate không tính chunk đó. Generator close không chứng minh rằng HTTP request đang blocked bị hủy ở provider.

### 3. Timeout limitation

| Câu hỏi | Kết quả source review |
|---|---|
| Kiểm tra trước provider call? | **Có**, `TracedLLM.chat` và `chat_stream` gọi `Budget.llm_exhausted()` trước logical call. |
| Kiểm tra giữa stream chunks? | **Có**, sau khi provider trả chunk và trước khi chunk được yield tiếp cho consumer. Đây không phải timer có thể interrupt thao tác `next()` đang chờ. |
| Hủy synchronous provider call đang treo? | **Không.** `TIMEOUT_S` không hủy thread/call đang chờ. Non-streaming có thể trả về sau deadline; với stream chờ chunk đầu hoặc chunk sau, kiểm tra chỉ chạy sau khi provider trả dữ liệu. |
| HTTP client timeout cấu hình? | **Không thấy cấu hình ứng dụng gắn `TIMEOUT_S` vào HTTP clients.** Gemini dùng `genai.Client(api_key=...)`; Anthropic dùng `Anthropic(api_key=...)`; không truyền timeout/http options ở đây. Không khẳng định SDK không có default timeout riêng. |

### 4. Regression evidence (không chạy lại)

- Lệnh ghi nhận full suite cuối: các biến PowerShell `PYTHONPATH=src`, `PG_TEST_DSN=postgresql://postgres@127.0.0.1:55441/agentic_rag`, `LLM_RPM=0`, `PGCONNECT_TIMEOUT=2`; sau đó `python -m pytest -q --durations=20`.
- Recorded result: **148 passed, 1 skipped, 0 failed, 0 errors**, 16.05s; `.pytest_cache` có 149 node IDs. Đây là **full suite**, không phải targeted run. Môi trường Python **3.10.0**, PostgreSQL **16 + pgvector** trên cluster mới/cô lập. Phiên bản cụ thể của extension pgvector không được lưu trong bằng chứng.
- Skip: `tests/test_adapters.py::test_anthropic_message_conversion` gọi `pytest.importorskip("anthropic")`; SDK `anthropic` không được cài. Test Gemini adapter chạy. Không có skip PostgreSQL trong full run vì DSN đã trỏ đến DB cô lập.
- Python test matrix: **3.10 tested locally**; **3.12 not tested in evidence available here**; **3.13 not tested** (Python 3.13 có trên máy nhưng test dependencies chưa có). CI workflow chỉ chứng minh matrix được cấu hình 3.10/3.12, không chứng minh GitHub Actions PASS. Dockerfile base là `python:3.10-slim`; image build/CI Docker job không được xác nhận chạy trong review này.

#### M0 regression inventory

| Chủ đề | Test/evidence | Kết luận và giới hạn |
|---|---|---|
| Student JSON vs PostgreSQL | `test_student_source_json_vs_postgres_same_student_different_gpa`, `test_student_tool_reads_configured_source_json_vs_pg` | Cùng SV001 cho JSON GPA 3.0 và PostgreSQL GPA 3.8; đường đi qua Tool Registry thật. |
| PostgreSQL unavailable | `test_postgres_unavailable_does_not_fallback_to_json` | DB unavailable raise; JSON chỉ được đọc khi source JSON được chọn. |
| Stream cancellation | `test_stream_cancellation_still_charges_budget_and_records_trace` | Đóng wrapper sau chunk đầu vẫn charge estimate/trace; không chứng minh provider request bị hủy ở mạng. |
| Budget enforcement | `test_budget_exhausted_by_llm_calls_tokens_and_timeout`, `test_traced_llm_rejects_call_after_call_limit_or_deadline`, ReAct/Plan budget tests | Preflight logical calls và fallback kết quả được kiểm tra; không có test chứng minh retry/fallback bị dừng giữa provider attempts hoặc dynamic output cap. |
| `complete_json` double charge | `test_aggregated_json_usage_does_not_double_charge_traced_calls` | Aggregate hai response được charge đúng một lần mỗi response. |
| Trace default-off | `test_trace_defaults_hide_content_and_redact_sensitive`, `test_default_jsonl_trace_omits_plain_content_and_remote_metadata` | Nội dung thường, IDs và error detail không được lưu khi default off. |
| Trace redaction | `test_trace_content_opt_in_is_redacted` | Opt-in vẫn redacts student ID, email, bearer/API token/secret patterns đã nêu. |

**Test maintenance review:** không thấy test cũ bị xóa trong diff đã kiểm tra. `tests/test_agent_core.py` chỉ thêm test và import. `tests/test_students_db.py` thêm test; fixture đổi import `psycopg` thành `importorskip`, nên môi trường thiếu dependency sẽ skip thay vì lỗi setup, nhưng các assertion hiện có không bị bỏ. `test_fast_steps.py` chỉ đặt `TRACE_CONTENT=1` cho test đang kiểm tra tool payload; assertion giữ nguyên. Trong `test_m0_foundation.py`, assertion error đổi từ full provider detail sang error class (phù hợp privacy default), còn test tool đổi từ kiểm tra các field đã redact sang khẳng định content fields bị loại hẳn khi default off. Trace identity assertion đổi từ raw ID equality sang pseudonym/non-raw. Không thấy test bị xóa; các thay đổi assertion trên được ghi nhận để người nghiệm thu biết.

### 5. Python support matrix

| Python | Trạng thái trong bằng chứng review |
|---|---|
| 3.10 | **TESTED**, full suite 148 passed / 1 skipped trên Python 3.10.0 |
| 3.12 | **NOT TESTED** trong phiên/bằng chứng M0 này; chỉ có trong `.github/workflows/ci.yml` matrix |
| 3.13 | **NOT TESTED**; interpreter có cài trên máy nhưng test dependency set chưa được cài |
| Minimum declaration | `pyproject.toml`: `>=3.10` |
| CI matrix | Cấu hình 3.10 và 3.12; đây không phải bằng chứng CI PASS |
| Docker | `python:3.10-slim`; build result chưa được xác minh trong review |

README nêu minimum Python 3.10 và CI matrix 3.10/3.12. Không dùng dòng matrix để suy ra Python 3.12 đã PASS; bằng chứng full suite ở trên chỉ là Python 3.10.0.

### Final Acceptance Table

| Criterion | Status | Evidence |
|---|---|---|
| Python Compatibility | **PASS WITH CAVEAT** | Minimum `>=3.10`; Python 3.10.0 full suite thật; 3.12/3.13 chưa test; CI chỉ cấu hình matrix |
| Student Repository | **PASS** | JSON/PG cùng student có giá trị khác nhau; PostgreSQL unavailable không fallback; PostgreSQL 16 thật |
| Streaming Budget | **IN REVIEW — BLOCKER** | Retry/fallback có thể vượt `MAX_LLM_CALLS`; không có dynamic output cap; stream chunk vượt ngưỡng bị bỏ khỏi estimate; timeout/cancel không interrupt provider đang blocked |
| Trace Privacy | **PASS WITH CAVEAT** | Default-off local/JSONL/Langfuse, pseudonym identity, redaction tests; opt-in chỉ redacts các pattern đã định nghĩa |
| Regression Testing | **PASS WITH CAVEAT** | Recorded full suite 148/1/0/0; 149 collected; 1 Anthropic skip; không chạy lại ở vòng review này |
| Documentation | **IN REVIEW** | Report này phân biệt minimum, matrix và actual tests; README hiện ghi “CI kiểm thử” nhưng chưa chứng minh GitHub Actions đã chạy/pass |
| Scope Review | **PASS WITH DISCLOSED UNKNOWN-ORIGIN WORKTREE** | Mixed hunks trong orchestrator/app/tools/base được phân loại ở trên; không clean/revert; M1 không bắt đầu |

**Kết luận:** giữ **M0 IN REVIEW**. Blocker là retry/fallback không bị giới hạn bởi Budget giữa các actual provider attempts, trái với tiêu chí “Retry không bypass Budget”. Thêm vào đó, giới hạn token không cap output theo remaining, còn README chưa có bằng chứng CI result để gọi 3.12 “tested”. Review chỉ được phép sửa báo cáo nên các điểm này không được thay đổi trong code/README ở lượt này. Người dùng quyết định bước tiếp theo; không bắt đầu M1.
