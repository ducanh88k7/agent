# M0-003 – Provider Attempt & Token Budget Architecture Review

**Loại tài liệu:** Design review only  
**Trạng thái:** Chờ người dùng duyệt; chưa sửa source, chưa chạy test, chưa cài package  
**Dung lượng trước review:** Ổ C: còn khoảng 6.63 GB. Đủ cho tài liệu và dự kiến thay đổi/test cục bộ thông thường; không có disk-space blocker.  
**Scope:** Chỉ M0-003. Không xử lý M1.

## Tóm tắt đề xuất

Chọn **C – Central provider-attempt execution boundary**. Ranh giới này là nơi duy nhất được phép bắt đầu một lần provider request. Mỗi lần bắt đầu request phải đặt reservation nguyên tử cho call và token trước khi gửi. Application retry/fallback đi qua cùng ranh giới. Tắt retry ẩn bên trong SDK hoặc cấu hình SDK chỉ thực hiện một request mỗi lần boundary gọi; nếu không thể tắt/quan sát retry của SDK thì chưa thể tuyên bố `MAX_LLM_CALLS` đếm đúng số request thực tế.

`TracedLLM` tiếp tục quản lý một logical call và trace. `Budget` quản lý hai bộ đếm riêng: logical calls và provider attempts. Lớp provider boundary giữ quota, reservation, usage reconciliation và hạn chế output. Không chuyển trách nhiệm quota sang trace.

Token estimate hiện tại dựa trên ký tự, không đủ chính xác để bảo đảm hard cap cho mọi model. Thiết kế sẽ dùng estimate bảo thủ để preflight và output cap phía provider; actual usage thay estimate sau response. Nếu input đã tiêu thụ hết quota, không gửi request. Khi không thể ước lượng input một cách đáng tin cậy, chọn fail-closed hoặc giới hạn cấu hình có chủ đích, thay vì coi estimate bằng 0.

## 1. Current Architecture

### Thành phần hiện có

| Thành phần | Vai trò hiện tại | Hạn chế liên quan ngân sách |
|---|---|---|
| `Budget` (`agent/guardrails.py`) | Lưu `llm_calls`, `tool_calls`, tổng token, deadline; có lock cho charge | `llm_calls` và token chủ yếu được charge sau khi logical call trả về. `llm_exhausted()` chỉ đọc trạng thái đã charge, không reserve slot/token đang chạy. |
| `TracedLLM` (`llm/traced.py`) | Bọc LLM theo request; preflight trước `chat`/`chat_stream`; ghi trace; estimate usage thiếu | Preflight một lần trước logical call. Không đứng giữa từng provider retry. Stream kiểm tra sau khi nhận chunk. |
| `LLMClient` (`llm/base.py`) | Interface provider trung lập; gọi `_chat`; retry application qua `retry_call(attempts=4)`; rate limit từng lần callback `attempt()` | Không có budget callback trong `attempt()`. Một lần logical `chat` có thể gọi adapter nhiều lần. SDK còn có thể tự retry bên dưới `_chat`. |
| `FallbackLLM` (`llm/fallback.py`) | Chạy primary; sau lỗi retryable mới gọi lại client với model dự phòng; stream fallback chỉ trước chunk đầu | Chuỗi fallback độc lập có thể thêm nhiều request. Counter retry thread-local của lần gọi cuối không đại diện primary + fallback. |
| `Usage` (`llm/base.py`) | Mang input/output token và `calls`; `add()` cộng usage, giữ `_charged_budget` để aggregate không charge lại | `calls` không định nghĩa rõ logical call hay HTTP attempt; retry thất bại không có response usage. Boolean provenance là bảo vệ cấp aggregate, không ghi danh tính từng attempt. |
| `complete_json` (`llm/base.py`) | Gọi JSON; nếu parse lỗi gọi repair một lần; tổng hợp usage cả hai response | Hai lần `chat` là hai logical calls. Aggregate được charge đúng một lần nhờ `_charged_budget`, nhưng không thay thế attempt accounting. |
| Retry policy (`retry.py`) | Tối đa 4 application attempts, retry lỗi được `is_retryable`, exponential delay + jitter | Không nhận Budget/deadline; không preflight trước retry. Retry từ provider SDK không được báo cho policy này. |
| Provider adapters | Gemini dùng `generate_content`/`generate_content_stream`; Anthropic dùng `messages.create`; map limit output provider-specific | Không cấu hình rõ HTTP timeout hoặc số SDK retry trong constructor. |

### Quan hệ module/class

```mermaid
classDiagram
    class AgenticRAG {
      +ask()
      +ask_stream()
      +_bind()
    }
    class Budget {
      +logical_calls
      +provider_attempts
      +tokens_used
      +tokens_reserved
      +reserve_attempt()
      +reconcile()
    }
    class TracedLLM {
      +chat()
      +chat_stream()
    }
    class FallbackLLM {
      +chat()
      +chat_stream()
    }
    class LLMClient {
      +chat()
      +chat_stream()
      +provider_attempt()
    }
    class RetryPolicy {
      +execute_attempts()
    }
    class ProviderAdapter {
      <<GeminiClient / AnthropicClient>>
      +_chat_once()
      +_chat_stream_once()
    }
    class Usage {
      +input_tokens
      +output_tokens
      +logical_calls
      +provider_attempts
      +estimated
    }

    AgenticRAG --> Budget : tạo mỗi request
    AgenticRAG --> TracedLLM : bind request
    TracedLLM --> FallbackLLM : trace logical call
    FallbackLLM --> LLMClient : primary / fallback model
    LLMClient --> RetryPolicy : application retry
    RetryPolicy --> Budget : preflight mỗi attempt
    LLMClient --> Budget : central attempt boundary
    LLMClient --> ProviderAdapter : đúng một SDK request
    ProviderAdapter --> Usage : actual provider usage
    TracedLLM --> Usage : trace/estimate
    Budget --> Usage : usage reconciliation
```

Trong code hiện tại `_bind()` bọc `self.llm` bằng `TracedLLM`. `make_llm()` có thể bọc adapter bằng `FallbackLLM`; do đó thứ tự runtime là `TracedLLM -> FallbackLLM -> LLMClient -> adapter`. Logical calls phát sinh ở router/direct/RAG/ReAct/Planner/Critic/summarization đều qua client này. `complete_json` có thể tạo logical call thứ hai cho JSON repair. PlanExecutor chạy step song song khi `PARALLEL_STEPS=True` (tối đa 4 worker); ReAct cũng chạy một số read-only tools song song, nhưng tool calls không phải provider calls.

### Luồng hiện tại và lỗi ownership

```mermaid
sequenceDiagram
    participant Agent
    participant Trace as TracedLLM
    participant FB as FallbackLLM
    participant Client as LLMClient
    participant Retry as retry_call
    participant SDK as Provider SDK
    participant Budget

    Agent->>Trace: chat(logical call)
    Trace->>Budget: llm_exhausted() (chỉ trạng thái đã charge)
    Trace->>FB: chat(primary)
    FB->>Client: chat(primary)
    Client->>Retry: retry tối đa 4 lần
    loop mỗi application attempt
      Retry->>SDK: _chat()
      Note over SDK: SDK có thể tự retry bên trong
    end
    Retry-->>FB: lỗi sau hết retry
    FB->>Client: chat(fallback)
    Client->>Retry: retry chuỗi khác
    Retry->>SDK: _chat(fallback)
    FB-->>Trace: response hoặc exception
    Trace->>Budget: charge sau khi chuỗi hoàn tất
```

## 2. Problem Analysis

1. **Logical call khác provider attempt.** Một lần agent gọi `chat()` là logical call. Mỗi lần HTTP request thật tới provider là provider attempt. Retry, fallback và SDK retry có thể tạo nhiều provider attempts trong một logical call.
2. **Call budget hiện tại không pre-reserve.** Hai worker cùng thấy một call slot còn trống có thể cùng gửi request. Lock chỉ bảo vệ phần charge sau cùng.
3. **Retry và fallback bị đếm thiếu.** `TracedLLM` đọc `last_retry_count()` sau cùng. Khi primary đã retry rồi fallback thành công, counter được reset trong chuỗi fallback, nên không có tổng chính xác primary + fallback. SDK retry không đi qua `retry_call` và không được thấy counter.
4. **Usage trên exception không đủ.** Nếu request thất bại trước response, code ước lượng prompt tokens và số retry application; không thể biết SDK đã gửi bao nhiêu HTTP requests hoặc provider đã tính phí bao nhiêu.
5. **Token budget chỉ post-hoc.** `max_tokens` theo call path (400/600/900/setting) không được cap theo `MAX_TOTAL_TOKENS - tokens_used`. Non-stream response có thể làm vượt quota. Stream nhận chunk rồi mới check quota.
6. **Reservation cần thiết với concurrency.** `PlanExecutor` có `ThreadPoolExecutor` khi `parallel_steps=True`; hiện tại mỗi worker cùng dùng một `Budget`, nhưng chỉ `charge_llm` được lock. Preflight riêng lẻ không đảm bảo không vượt call/token quota.

### Retry bên trong SDK

- Trong môi trường review, metadata cho thấy `google-genai 1.69.0` được cài. Adapter gọi `genai.Client(api_key=...)` mà không truyền `http_options`. Adapter không tự đặt retry/timeout options. Tài liệu chính thức của Python Gen AI SDK mô tả `HttpRetryOptions.attempts` và cho biết số attempts gồm request gốc; thiết lập 1 nghĩa là không retry. Xem [Google Gen AI SDK API](https://googleapis.github.io/python-genai/genai.html) và [SDK implementation](https://github.com/googleapis/python-genai/blob/main/google/genai/_api_client.py). Version range trong `pyproject.toml` là `google-genai>=1.0`, không có upper bound, nên default cụ thể có thể đổi theo version.
- `anthropic` không được cài trong môi trường review. `pyproject.toml` khai báo `anthropic>=0.40`; adapter khởi tạo `Anthropic(api_key=...)` không cấu hình `max_retries` hoặc `timeout`. Tài liệu SDK hiện hành mô tả tự retry và option `max_retries`; cần xác nhận behavior trên version được chốt trước khi triển khai. Xem [Anthropic Python SDK configuration](https://github.com/anthropics/anthropic-sdk-python#configuring-the-http-client) và [SDK retry/timeout configuration](https://github.com/anthropics/anthropic-sdk-python#retries).
- Vì dependency range rộng và SDK retry có thể thay đổi theo version/backend, giải pháp an toàn là cấu hình rõ một SDK attempt cho từng lần gọi boundary, pin/giới hạn version tương thích nếu cần, rồi để retry policy của ứng dụng làm chủ số attempt. Nếu SDK/backend vẫn có hidden transport retry không thể tắt hoặc đo, acceptance “mỗi HTTP attempt tính đúng một lần” không đạt; phải báo limitation thay vì tuyên bố ENFORCED.

> Lưu ý: SDK metadata và tài liệu đã đọc; không thực hiện request thật tới provider. Môi trường không có Anthropic package nên không xác minh được runtime của adapter Anthropic.

## 3. Design Alternatives

| Phương án | Ownership | Ưu điểm | Nhược điểm / lý do không chọn |
|---|---|---|---|
| **A. Budget check trong `TracedLLM`** | Trace wrapper trước logical chat | Thay đổi nhỏ; mọi agent path đã dùng wrapper; giữ trace logic tập trung | Chỉ nhìn thấy logical call; không nằm giữa từng app retry/fallback/SDK attempt; không giải quyết reservation atomic ở cấp request; trộn trace với policy enforcement. Không đủ. |
| **B. Budget check trong retry/fallback executor** | Retry/fallback policy kiểm tra trước từng lần gọi | Biết retry/fallback attempt; thay đổi ít adapter | SDK nội bộ vẫn retry dưới `_chat`; code retry và fallback có thể phát triển nhiều nhánh; stream có semantics riêng; token reservation dễ bị lặp/không đồng bộ; chưa có một điểm duy nhất bảo vệ mọi provider request. Tốt hơn A nhưng không đủ nếu SDK retry ẩn. |
| **C. Central provider-attempt execution boundary** | Một boundary cấp `LLMClient`/adapter bắt đầu mỗi provider request; `Budget` cấp reservation | Điểm duy nhất để reserve call/token, cap output, ghi failed attempt và reconcile; retry/fallback gọi lại cùng boundary; adapter có thể khóa SDK retries | Cần thay interface nội bộ để chuyển context budget tới provider; cần chỉnh adapter và test SDK options; phải đảm bảo mọi adapter/stream thực sự đi qua boundary. |

### Phương án chọn

Chọn **C**, với phân công rõ:

- `TracedLLM`: tăng `logical_calls` một lần cho mỗi lần gọi public `chat`/`chat_stream`, giữ trace/latency; không quyết định số HTTP request.
- `RetryPolicy` / `FallbackLLM`: quyết định có thử lại hoặc chuyển model không; trước mỗi retry chúng kiểm tra deadline và khả năng quota. Mọi lần thử phải gọi chung provider boundary.
- `LLMClient` provider-attempt boundary: ngay trước một SDK request, gọi `Budget.reserve_attempt()` nguyên tử, xác định output cap theo reservation, gọi adapter “one SDK request”, sau đó reconcile response usage hoặc failed-attempt estimate.
- `Budget`: nguồn chuẩn của `logical_calls`, `provider_attempts`, token used/reserved, tool calls, deadline. Giữ bộ đếm tool độc lập.
- SDK adapters: nhận `max_output_tokens` đã cap; đặt SDK retries về 0 (hoặc một request tổng cộng, tùy semantics API) để không ẩn nhiều network attempts bên trong một reservation.

Ranh giới này không yêu cầu đổi framework hay kiến trúc ứng dụng. Đây là thay đổi nội bộ trong lớp LLM hiện có. Không thay đổi API public của FastAPI hoặc database schema.

## 4. Provider Attempt Accounting

### Định nghĩa bộ đếm

- **Logical call:** một invocation của `TracedLLM.chat()` hoặc `TracedLLM.chat_stream()`. JSON repair là logical call mới; tổng hợp `Usage` không tạo logical call.
- **Provider attempt:** một lần boundary sắp gửi request qua SDK tới provider. Ghi nhận attempt ngay trước send. HTTP lỗi, timeout, response lỗi hoặc provider reject vẫn tính một attempt nếu request đã được bàn giao cho SDK/transport.
- **SDK internal retry:** mỗi HTTP request bên trong SDK cũng là provider attempt. Để đếm chính xác, tắt internal retries hoặc cung cấp hook đếm từng HTTP request. Không coi một SDK call là một attempt nếu SDK có thể gửi nhiều HTTP request.
- **Tool call:** giữ `tool_calls` riêng; không cộng vào LLM call counters.

### Quy trình attempt được chọn

1. Tạo logical call id ở `TracedLLM`, chỉ tăng logical counter một lần.
2. Trước provider request, boundary ước lượng input và tính requested output cap.
3. Dưới lock, kiểm tra deadline, provider attempt còn lại, và tổng token used + reserved. Nếu không đủ, raise `BudgetExceeded` trước network request.
4. Tạo reservation id; tăng `provider_attempts` không hoàn tác. Giữ input/output token reservation cho request đang chạy.
5. Adapter gửi đúng một request với output cap.
6. Response thành công: actual usage nếu provider có; nếu không, estimate input/output. Reconcile reservation thành actual usage. Nếu actual > reserve, ghi overrun để kiểm soát những gì không thể ngăn phía provider.
7. Exception: attempt count giữ nguyên. Nếu adapter có bằng chứng request chưa được gửi, có thể release token reservation; nếu request có thể đã tới provider thì chốt estimated input cost bảo thủ và không giả vờ biết actual usage.
8. Retry/fallback chỉ tiếp tục nếu lỗi retryable và `Budget` cho phép reservation kế tiếp. Nếu không, trả `BudgetExceeded` với nguyên nhân quota/deadline và giữ lỗi gốc làm cause, không che bằng fallback local.

`complete_json` tiếp tục trả aggregate usage cho caller. Aggregate chỉ là báo cáo usage của các response; không gọi `Budget.reserve_attempt` hoặc charge attempt. Chỉ attempt boundary được tăng provider-attempt count. Có thể giữ cơ chế provenance hiện tại trong giai đoạn tương thích; về dài hạn tránh dùng `Usage.calls` làm authoritative attempt counter.

## 5. Token Budget Reservation

### Công thức dự kiến

```text
remaining = max_total_tokens - tokens_used - tokens_reserved
estimated_input = estimate(provider/model, system + messages + tools)
output_room = remaining - estimated_input
output_cap = min(requested_max_output, output_room)
```

- Nếu `estimated_input >= remaining`, `output_room <= 0`, hoặc call không thể nhận tối thiểu output đã cấu hình: raise `BudgetExceeded`, không gọi provider.
- `output_cap` được truyền qua provider-specific adapter; mỗi retry/fallback tính lại sau reservation trước đó.
- Khi response có actual usage, bỏ reservation và cộng actual usage. Khi thiếu usage, thay reservation bằng estimate được gắn `estimated=True`.
- Khi lỗi mơ hồ sau khi request đã gửi, conservative accounting giữ estimated input usage (hoặc một reserved upper bound theo policy), vì provider có thể đã xử lý request. Điều này có thể overcount; mục tiêu là không cho phép quota bị lách.
- Một estimated input không thể đảm bảo token thật tuyệt đối. Bản đầu có thể dùng estimator hiện tại `CHARS_PER_TOKEN` nhưng phải gọi rõ là estimate, chọn hệ số bảo thủ và có integration tests. Nếu cần hard accounting chính xác theo model, cần provider tokenizer/count-tokens API; đó là phạm vi có thể phát sinh thêm thiết kế và dependency/API work.

### Provider-specific output parameter

| Provider | API hiện trong source | Cách áp dụng cap |
|---|---|---|
| Gemini | `GenerateContentConfig(max_output_tokens=...)` trong `gemini_client.py` | Cap `max_output_tokens` theo reservation. Streaming cũng gửi cùng config cap trước khi mở response stream. |
| Anthropic | `messages.create(max_tokens=...)` trong `anthropic_client.py` | Cap `max_tokens` theo reservation. Không đổi tham số thành tên dùng chung ở payload. |
| Provider mới | Phải đọc adapter/API chính thức và xác định parameter thực tế | Adapter khai báo hàm chuyển `output_cap` sang API parameter riêng; không giả định provider nào cũng nhận `max_tokens`. |

### Parallel Planner

`PARALLEL_STEPS=True` cho phép tối đa bốn worker. `Budget.reserve_attempt()` phải thực hiện kiểm tra + tăng `provider_attempts` + cộng `tokens_reserved` trong **cùng một lock/transaction**. Hai worker tranh slot cuối: chỉ một worker nhận reservation; worker còn lại không phát request. Sau response, `reconcile(reservation_id, usage)` cũng atomic và idempotent theo reservation id.

Không giữ lock trong lúc chờ mạng. Reservation giữ chỗ logic, còn response có thể hoàn tất thứ tự bất kỳ. Nếu request timeout/cancel, reservation được reconcile trong `finally` theo trạng thái actual/estimated/unknown; không bỏ reservation treo.

## 6. Streaming Behavior

1. **Trước stream:** estimate input, reserve attempt và token quota, tính output cap, gửi request với provider generation limit. Nếu input đã hết quota thì không khởi tạo request.
2. **Provider generation limit:** cap Gemini `max_output_tokens` hoặc Anthropic `max_tokens` để yêu cầu provider dừng sinh ở trần output. Đây là biện pháp chính giảm token tạo/billing.
3. **Application-side output limit:** theo dõi output estimate; không yield chunk có thể làm application output vượt số token đã reserve. Chunk granularity có thể lớn hơn một token; có thể cắt text tại ranh giới token/UTF-8 an toàn chỉ khi implementation có tokenizer/decoder phù hợp. Không tuyên bố cắt chính xác bằng ký tự nếu tokenization không có.
4. **Reconciliation:** nếu stream trả usage event cuối, dùng actual usage. Hiện adapter Gemini chỉ yield text và không expose usage cuối; Anthropic streaming chưa có adapter riêng trong source đã xem. Khi không có usage, charge estimate dựa trên input + text đã nhận, `estimated=True`. Nếu provider đã sinh nội dung chưa được consumer nhận, local estimate có thể thấp hơn provider bill; output generation cap và reservation là lớp bảo vệ chính.
5. **Budget vượt trong stream:** không yield phần vượt application limit; đóng iterator/response và reconcile phần đã nhận. Việc đóng iterator không chứng minh request provider đang blocked đã bị dừng ngay.
6. **Cancellation:** generator `finally` reconcile partial usage, release/settle reservation và ghi trạng thái cancelled. SDK stream/response phải được close nếu API hỗ trợ. Nếu network read đang block, chỉ SDK read timeout mới giới hạn thời gian; không dùng thread termination không an toàn.
7. **Exception:** failed attempt vẫn count. Retry stream chỉ được phép nếu chưa phát chunk tới caller; sau khi đã phát output, không fallback sang model khác vì sẽ tạo câu trả lời ghép sai. Nếu retry trước chunk, lần retry mới cần attempt reservation mới.

Phân biệt rõ: generation cap là yêu cầu cho provider; app-side limit ngăn thêm output đi tới consumer; usage reconciliation là kế toán sau attempt. Post-hoc accounting một mình không thể ngăn provider đã sinh hoặc tính phí token.

## 7. Timeout

### Hiện trạng được xác minh

- `TIMEOUT_S` mặc định 120 giây (`config.py`), `Budget` tạo `deadline` bằng monotonic clock.
- `TracedLLM` kiểm tra trước logical call; stream kiểm tra sau khi nhận chunk và trước yield. Không thể cắt synchronous provider call đang chờ response/chunk.
- Gemini hiện khởi tạo `genai.Client(api_key=...)`; không truyền `http_options`.
- Anthropic hiện khởi tạo `Anthropic(api_key=...)`; không truyền `timeout`/HTTP client options. Package không được cài ở môi trường review nên chỉ source/config đã xác minh.

### Thiết kế đề xuất

| Timeout | Đề xuất | Vai trò/giới hạn |
|---|---|---|
| Connection timeout | Cấu hình giới hạn connect của HTTP client nếu SDK/version hỗ trợ riêng; nếu không, dùng timeout tổng SDK | Giới hạn DNS/connect/TLS wait theo khả năng transport. Không nhầm với application deadline. |
| Request/read timeout | Cấu hình SDK client timeout nhỏ hơn hoặc bằng `TIMEOUT_S`; Anthropic SDK cho phép timeout cấu hình client; Gemini `HttpOptions.timeout` hỗ trợ request timeout dạng SDK | Cắt request/chunk read bị treo; exact semantics phải xác nhận trên version pin và transport dùng thật. |
| Application deadline | Giữ monotonic deadline trong `Budget`; check trước reservation, giữa chunks, trước retry/fallback, và trước backoff | Điều khiển toàn bộ pipeline; không tự interrupt synchronous thread. |
| Stream deadline | Mỗi next/read được giới hạn bởi SDK read timeout; sau chunk check application deadline; backoff không vượt deadline còn lại | Khi stream đang block, kiểm tra Python chỉ chạy sau khi SDK trả control; SDK timeout là yếu tố cần thiết. |

Không thêm thread kill/cancellation không an toàn. Timeout của SDK có thể được phân loại thành lỗi retryable; retry policy vẫn phải xác nhận còn deadline và quota trước attempt tiếp theo. Tài liệu official về option có thể thay đổi theo SDK version: [Google Gen AI SDK API](https://googleapis.github.io/python-genai/genai.html), [Anthropic Python SDK](https://github.com/anthropics/anthropic-sdk-python).

## 8. Input / Output / Flow

**Input:** messages, system prompt, requested output cap, model, stream flag, request-scoped `Budget`, application deadline, provider adapter, retry/fallback policy.

**Output:** `LLMResponse`/chunks và usage; budget counters có `logical_calls`, `provider_attempts`, `tool_calls`, `tokens_used`, `tokens_reserved`; trace usage ghi actual hoặc estimated; lỗi rõ `BudgetExceeded`, provider error, timeout hoặc cancellation.

### Luồng thành công

```mermaid
sequenceDiagram
    participant A as Agent / complete_json
    participant T as TracedLLM
    participant R as Retry + Fallback policy
    participant B as Budget reservation boundary
    participant P as Provider adapter / SDK

    A->>T: logical chat
    T->>B: register logical call
    T->>R: call
    R->>B: reserve attempt + input/output token room (atomic)
    B-->>R: reservation + capped output
    R->>P: one SDK request
    P-->>R: response + actual usage (nếu có)
    R->>B: reconcile reservation
    R-->>T: response
    T-->>A: response/trace
```

### Luồng lỗi / hết quota

```mermaid
flowchart TD
    A[Logical call] --> B{Application deadline còn?}
    B -- Không --> E[BudgetExceeded: deadline]
    B -- Có --> C[Ước lượng input và output room]
    C --> D{Atomic reservation thành công?}
    D -- Không --> F[Không gửi provider request]
    D -- Có --> G[Gửi đúng một SDK request]
    G --> H{Thành công?}
    H -- Có --> I[Actual usage hoặc estimate; reconcile]
    H -- Không --> J[Giữ provider attempt; reconcile unknown/estimated]
    J --> K{Retryable và còn quota/deadline?}
    K -- Có --> C
    K -- Không --> L[BudgetExceeded hoặc provider error rõ ràng]
```

## 9. File Impact

Chỉ các hunk thuộc M0-003 dự kiến; trước khi triển khai phải recheck `git diff` hiện thời để không ghi đè thay đổi chưa commit. File có thay đổi ngoài M0 sẽ chỉ sửa đúng hunk liên quan. Không thay đổi API public hoặc schema database.

| File | Loại | Thay đổi dự kiến | Lý do | Rủi ro |
|---|---|---|---|---|
| `src/agentic_rag/agent/guardrails.py` | Must change | Thêm `BudgetExceeded`, atomic attempt/token reservation, logical/provider counters, deadline check, idempotent reconciliation | Owner duy nhất của quota; concurrency-safe | Thay semantics `llm_calls` cần giữ compatibility hoặc alias; không giữ lock trong network call |
| `src/agentic_rag/llm/base.py` | Must change | Chèn central provider-attempt boundary; retry callback đi qua boundary; tách one-request adapter call; sửa Usage semantics/metadata; preserve `complete_json` aggregate | Retry/response đều cần một điểm ghi nhận | Abstract/private method và mock adapter compatibility; stream laziness |
| `src/agentic_rag/llm/traced.py` | Must change | Tăng logical calls; truyền Budget/context xuống call chain; trace attempt/usage/cancellation mà không tự charge lần nữa | Tách tracing khỏi provider-attempt ownership | Tránh double-count với `Usage` và `complete_json`; thread-safe trace events |
| `src/agentic_rag/llm/fallback.py` | Must change | Fallback kiểm tra lỗi/deadline/quota và route mọi model attempt qua cùng boundary; không fallback khi quota hết; streaming chỉ fallback trước chunk | Primary + fallback phải cùng request Budget | Giữ đúng exception cause, thread-local metadata có thể nhầm giữa worker |
| `src/agentic_rag/retry.py` | Must change | Retry callback consult boundary trước mỗi attempt; không sleep quá deadline; lỗi BudgetExceeded không retry | Retry policy không được bypass attempt/token quota | Retry classification; không nuốt lỗi Budget; retry delay có thể làm timeout |
| `src/agentic_rag/llm/gemini_client.py` | Must change | Dùng `max_output_tokens` cap; cấu hình `HttpOptions` timeout/retry rõ; expose/close stream usage nếu API hỗ trợ | Đúng API provider; disable hidden retry | Google SDK version range rộng; API khác nhau giữa versions/backend |
| `src/agentic_rag/llm/anthropic_client.py` | Must change | Dùng `max_tokens` cap; cấu hình timeout/max_retries rõ; xử lý stream/usage nếu bổ sung | Đúng API provider | Anthropic chưa cài trong env này; phải xác minh với version supported |
| `src/agentic_rag/agent/orchestrator.py` | May change | Chỉ nếu cần đưa `logical_calls`/`provider_attempts` vào response usage hoặc chuyển attempt summary; giữ API cũ nếu không cần | Metrics per request | Thêm field response là API additive nhưng cần compatibility review; không bắt buộc cho enforcement nội bộ |
| `src/agentic_rag/agent/planner.py` | May change | Chỉ nếu budget exhaustion cần dừng parallel step scheduling sớm; reservation boundary vẫn là enforcement cuối cùng | Làm graceful degradation rõ hơn cho parallel planner | Future đã submit không thể hủy sync provider call; không dựa vào check ở loop thay cho atomic reserve |
| `src/agentic_rag/config.py` | May change | Chỉ khi quyết định tách connect/read/request timeout settings hoặc estimator policy thành config | Điều khiển rõ thời gian/token estimator | Thêm biến env tăng config surface; ưu tiên dùng `TIMEOUT_S` và SDK knobs hiện có trước |
| `tests/test_m0_foundation.py` | Tests | Thêm reservation, cap, usage, cancellation, concurrency test | Regression M0 budget | Test đồng thời phải deterministic, không sleep/network |
| `tests/test_resilience.py` | Tests | Retry + primary/fallback total attempts, budget exhaustion, retry limit tests | Bao phủ recovery paths hiện có | Fake transport cần chứng minh mỗi SDK request, không chỉ `_chat` invocation |
| `tests/test_adapters.py` hoặc test adapter mới | Tests | Fake SDK client verify correct provider output key, SDK retry=one, timeout values | API parameters provider-specific | Có thể cần conditional skip nếu optional SDK thiếu; core budget tests không được skip |
| `README.md` | Documentation | Mô tả logical calls vs provider attempts, reservation estimate, provider timeouts và limits | Người dùng hiểu config/hành vi | Chỉ sau khi implementation/test xác nhận; không ghi claim vượt evidence |
| `docs/implementation/m0-foundation-stabilization.md` | Documentation | Cập nhật acceptance và test evidence sau triển khai thật | Báo cáo M0 phải theo source | Không cập nhật trạng thái PASS trước khi regression thật đạt |

Không dự kiến dependency mới. Việc pin chặt SDK versions là lựa chọn may-change; cần cân nhắc compatibility/security update policy trước khi quyết định.

## 10. Test Plan

Chưa có test nào được thêm hoặc chạy trong design review này. Khi người dùng duyệt và implementation hoàn tất, chạy test liên quan trước rồi full suite hợp lệ. Các test phải dùng fake SDK/transport, không gửi request thật và không dùng shim che dependency.

| # | Regression case | Expected Behavior |
|---:|---|---|
| 1 | Retry attempts không vượt `MAX_LLM_CALLS` | Mỗi lần provider request reserve một slot trước send. Hết slot thì retry dừng, không request thêm; `provider_attempts <= max_llm_calls`. |
| 2 | Fallback attempts không vượt budget | Primary retries và fallback model dùng chung Budget. Fallback bị từ chối trước request nếu hết slot. |
| 3 | Primary + fallback được tính tổng | Ví dụ primary 2 failed requests + fallback 1 success => 1 logical call, 3 provider attempts; tổng tokens gồm usage/estimate mỗi attempt. |
| 4 | Failed attempt vẫn được tính | Request attempt tăng counter ngay trước send; timeout/server error vẫn giữ attempt count. Token reconcile theo actual hoặc conservative estimate/unknown policy. |
| 5 | `complete_json` không double-charge | JSON parse failure + repair là 2 logical calls (nếu định nghĩa call mỗi `chat`) và số provider attempts chính xác; aggregate `Usage` không làm Budget cộng lần hai. |
| 6 | Output tokens bị cap theo remaining | Nếu input estimate 40, remaining 100, requested 80 => adapter nhận cap không quá 60; xác nhận Gemini nhận `max_output_tokens`, Anthropic nhận `max_tokens`. |
| 7 | Input đã dùng hết budget thì không gọi provider | Estimated input >= token room => `BudgetExceeded`; fake adapter call count bằng 0. |
| 8 | Stream over-budget không trả thêm nội dung vượt app limit | Chunk vượt cap không được yield; stream đóng/reconciles partial. Không khẳng định provider dừng ngay nếu transport/API không dừng ngay. |
| 9 | Stream cancellation reconciliation | Đóng consumer sau chunk => provider attempt vẫn count; reservation settled partial/estimated một lần; trace có cancelled/estimated; không double charge khi generator close lặp. |
| 10 | Concurrent attempts không vượt call budget | Nhiều Planner workers tranh một slot: đúng một reserve/provider call thành công; lock bảo vệ counter và reservation. |
| 11 | Provider timeout khác application deadline | SDK timeout tạo provider timeout error; application deadline hết trước request/retry tạo `BudgetExceeded` deadline; cả hai không bị báo cùng loại. |
| 12 | Retry exhaustion trả lỗi rõ | Sau policy attempts hết, caller nhận provider error cuối với retry count/attempt summary; không chuyển thành “budget exceeded” trừ khi chính quota đã chặn. |

### Bổ sung cần để test đúng SDK retry

- Fake provider transport kiểm tra số HTTP requests, không chỉ số lần gọi `_chat`.
- Gemini test xác nhận option retry không cho SDK gửi request thứ hai trong một boundary attempt.
- Anthropic test xác nhận `max_retries=0` hoặc tương đương trên version được pin.
- Một integration/config test xác nhận request timeout thực sự truyền tới SDK client mà không gọi network.
- Optional SDK thiếu có thể khiến adapter-specific test **SKIPPED**, nhưng các test core reservation/retry/fallback phải chạy bằng fake boundary và không skip.

## 11. Risks and Limitations

1. **Tokenizer estimate:** estimate ký tự sai khác tokenizer thật; không thể hứa tổng token billing chính xác nếu provider usage thiếu hoặc request thất bại không có response. Reservation bảo vệ app quota theo estimate, không thay thế provider bill record.
2. **Request đã rời process:** nếu timeout sau khi gửi, client không biết provider đã xử lý/charge chưa. Giữ conservative token charge có thể overcount; release reservation có thể undercount. Cần state `unknown/estimated` và chính sách minh bạch.
3. **SDK retry ẩn:** version ranges hiện không pin upper bound. Cần cấu hình/tắt retry và kiểm tra adapter versions; nếu backend tự retry không quan sát được thì không thể chứng minh one HTTP attempt per reservation.
4. **Stream cancellation:** đóng Python generator không bảo đảm server dừng generation ngay. Provider cap + SDK read timeout là lớp chính; cancellation chỉ reconcile phần ứng dụng biết.
5. **Concurrency/futures:** reservation atomic chặn overcommit mới; không hủy an toàn những call synchronous đã chạy. Không tạo thread termination.
6. **Compatibility:** `Usage.calls`, Budget `llm_calls` và response usage có thể đã được consumers dùng. Cần inventory call sites và giữ alias/additive fields nếu cần; không đổi public API mà chưa review.
7. **Provider semantics:** Gemini/Anthropic options phải được kiểm tra với dependency versions thực tế và API/backend cấu hình. Không suy rộng tham số provider này sang provider khác.
8. **Retry latency:** application retry/backoff cùng provider timeout phải còn trong application deadline. Không ngủ retry nếu delay vượt remaining deadline.
9. **Fallback partial stream:** fallback sau khi chunk đã đi tới caller sẽ nối câu trả lời sai; chỉ fallback trước chunk đầu.

## 12. Acceptance Criteria

| Tiêu chí | Điều kiện đạt |
|---|---|
| Logical/provider counters | Mỗi request có logical call count riêng và provider attempt count riêng; tools vẫn tách; response usage compatibility được review. |
| Mỗi actual attempt ghi nhận đúng một lần | Fake transport chứng minh mọi HTTP request, kể cả failed request, có đúng một reservation/counter; SDK internal retries bị disable hoặc được hook đếm. |
| Retry không bypass | Trước mọi application retry có Budget preflight/reservation và deadline check; hết quota thì không gọi network. |
| Fallback không bypass | Primary + fallback cùng request Budget; failed primary attempts giữ count; fallback chỉ diễn ra khi policy và Budget cho phép. |
| Aggregate idempotent | `complete_json` aggregate không charge lại provider attempts/token đã reconcile; test double-charge giữ pass. |
| Token reservation/output cap | Input estimate, reserved output, remaining budget được tính atomic; Gemini nhận `max_output_tokens`, Anthropic nhận `max_tokens`; không có request nếu input hết quota. |
| Usage reconciliation | Actual provider usage được ưu tiên; estimated usage có cờ; stream/error/cancel settle reservation đúng một lần; unknown status không bị gọi actual. |
| Concurrency | Planner workers không thể cùng sử dụng vượt call/token reservation; test concurrent deterministic. |
| Streaming semantics | Provider generation cap được đặt trước request; app không yield vượt giới hạn đã định; tài liệu nêu rõ generator close không đảm bảo stop tức thời tại server. |
| Timeout | SDK request timeout được cấu hình theo provider API; application deadline vẫn riêng; timeout/provider error được phân biệt; không thread kill. |
| Regression | 12 cases ở trên pass; test adapter optional được phân loại; test liên quan và full suite chạy đúng môi trường, có kết quả thực tế. |

## Chờ duyệt

Đề xuất duyệt phương án **C** và nguyên tắc sau trước khi implementation:

1. `MAX_LLM_CALLS` giới hạn **provider attempts**, trong khi metric riêng thể hiện logical calls.
2. Provider SDK retries được tắt/đặt rõ về một request; application retry/fallback duy nhất được phép tạo attempt tiếp theo.
3. `MAX_TOTAL_TOKENS` là quota theo actual usage khi có và estimated/reserved usage khi không có; không cam kết khớp billing tuyệt đối khi provider không trả usage.
4. Budget reservation được atomic cho Planner parallel workers; synchronous request đang chạy chỉ bị giới hạn bằng SDK timeout, không kill thread.
5. Không đổi API/schema; nếu cần bổ sung field usage public, sẽ trình bày compatibility impact riêng trước khi sửa.

**Chưa sửa code. Chờ người dùng duyệt phương án trước khi bắt đầu implementation M0-003.**
