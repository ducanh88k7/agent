# M1-001 — Authentication & Principal: Codebase Inspection Report

**Ngày kiểm tra:** 2026-12-14  
**Phạm vi:** Read-only inspection cho **M1-001 (Authentication & `Principal`)** đối chiếu với Quyết định Kiến trúc đã chốt.  
**Trạng thái:** Chỉ đọc & phân tích — **chưa chỉnh sửa source code, chưa cài package, chưa đổi DB/env**.

---

## 1. Bối cảnh & Định hướng Kiến trúc đối chiếu

1. **Authentication (đã chốt):** Sử dụng **JWT HS256** trong `src/agentic_rag/auth.py`, xây dựng `Principal` làm đối tượng danh tính đáng tin cậy.
2. **Cấu hình (đã chốt):** `AUTH_SECRET`, `AUTH_MODE=dev_header` chỉ dành cho development/testing cô lập. Production tuyệt đối không tin tưởng raw `X-User-Id` hoặc role do client gửi.
3. **Phạm vi M1-001:** Inspection toàn bộ điểm nhận diện danh tính, kiểm tra khóa, rate limit, session, tools, frontend, deploy và test liên quan đến Authentication & `Principal`.

---

## 2. Bản đồ hiện trạng các điểm chạm Identity & Auth trong Codebase

### 2.1. Tầng HTTP API (`src/agentic_rag/app.py`)
- **Kiểm tra khóa tĩnh `_check_key` (`app.py:L91–94`):**
  - Đọc `os.getenv("API_KEY")`. Nếu biến môi trường trống, bỏ qua kiểm tra (`if expected and x_api_key != expected`).
  - Nếu có `API_KEY`, mọi caller dùng chung một khóa tĩnh, không phân biệt người dùng hay vai trò (`role`).
- **Tin tưởng header thô `X-User-Id` (`app.py:L121–147, L179–196`):**
  - `/chat` (`L118–132`), `/chat/stream` (`L138–172`), `/pending` (`L178–183`), `/confirm` (`L186–201`) đều nhận trực tiếp `x_user_id: str | None = Header(default=None)`.
  - Truyền thẳng `x_user_id` vào `_sessions.get(req.session_id, x_user_id)`, `engine().ask(..., user_id=x_user_id)`, `_confirm_cb(x_user_id, session.id)`, `_pending.list_for(x_user_id)`, và `_pending.take(req.action_id, x_user_id)`.
- **Kiểm tra chủ sở hữu Session (`app.py:L126–127, L146–147`):**
  - Chỉ kiểm tra `if session.user_id != x_user_id: raise HTTPException(403, ...)`.
  - Khi cả hai cùng là `None` (phiên ẩn danh), điều kiện `None != None` là `False` → cho phép truy cập chéo nếu biết `session_id`.
- **Rate Limit Dependency (`app.py:L58–63, L118, L138, L186`):**
  - `dependencies=[Depends(rate_limit)]` nhận `request: Request`, gọi `client_key(request)` trước khi endpoint xử lý logic nghiệp vụ.
- **Health Endpoint (`app.py:L104–112`):**
  - `GET /health` không yêu cầu auth và không gắn `rate_limit`.

### 2.2. Rate Limiting (`src/agentic_rag/ratelimit.py`)
- **`client_key(request)` (`ratelimit.py:L43–51`):**
  - Thứ tự ưu tiên hiện tại: `X-Api-Key` (`L45–46`) > `X-User-Id` (`L47–48`) > `X-Forwarded-For` (khi `TRUST_PROXY=1`, `L49–50`) > `request.client.host` (`L51`).
  - **Lỗ hổng:** Khi không bật `API_KEY` (hoặc trước khi `X-User-Id` được xác thực), kẻ tấn công chỉ cần đổi giá trị `X-User-Id` hoặc `X-Api-Key` giả mỗi request để nhận một token bucket mới.

### 2.3. Human Approval (`src/agentic_rag/confirmations.py`)
- **`PendingActions` (`confirmations.py:L27–58`) & `make_confirm_callback` (`L61–69`):**
  - `PendingAction.user_id` nhận chuỗi `user_id` từ `app.py` (tức `X-User-Id` thô).
  - Nếu `not user_id`, `make_confirm_callback` từ chối tạo pending action (`L64–65`).
  - `take(action_id, user_id)` kiểm tra `a.user_id != user_id` (`L55`). Độ an toàn hoàn toàn phụ thuộc vào độ tin cậy của `user_id` từ tầng API.

### 2.4. Tools & Student Repository (`src/agentic_rag/tools/base.py`, `builtin.py`, `students.py`)
- **`ToolContext` (`tools/base.py:L18–25`):**
  - Chứa `user_id: str | None = None`, không có trường `roles` hay `department` (sẽ cần cho ACL ở M5 hoặc RBAC ở admin endpoints).
- **`get_student_record` (`tools/builtin.py:L128–147`):**
  - Đọc dữ liệu hoàn toàn từ `ctx.user_id` (`L132–134`), `validate_args` đã chặn tham số thừa từ LLM (`tools/base.py:L74–75`). Tuy nhiên do `ctx.user_id` bắt nguồn từ `X-User-Id`, bảo vệ ở tầng tool bị vô hiệu hóa ở tầng HTTP.
- **`submit_leave_request` (`tools/builtin.py:L152–163`):**
  - Ghi `user: ctx.user_id` vào `leave_requests.jsonl`.

### 2.5. Session, Cache & Observability (`memory.py`, `cache.py`, `orchestrator.py`, `observability.py`)
- **`SessionStore` / `PgSessionStore` (`agent/memory.py:L73–150`):**
  - `get(session_id, user_id)` tra cứu theo `session_id` thuần túy, không kiểm tra `user_id` ở tầng store.
- **`AnswerCache` (`cache.py:L62–153`, `orchestrator.py:L104, L129, L190, L268`):**
  - `lookup` và `store` không nhận `user_id` / `scope_key`.
- **`Tracer.set_identity` (`observability.py:L195–207`):**
  - Nhận `user_id` và `session_id` từ `orchestrator.py` để hash pseudonymization.

### 2.6. Frontend, Deploy, CLI & Tests
- **Frontend (`frontend/index.html:L55–56, L86`):**
  - Hiện gửi `X-User-Id` (mặc định `SV001`) và `X-Api-Key` từ ô nhập bên phải; chưa có trường nhập Bearer JWT hay luồng đăng nhập.
- **Deploy (`deploy/docker-compose.prod.yml:L31`, `docker-compose.yml:L37`):**
  - `docker-compose.prod.yml` bắt buộc `API_KEY=${API_KEY:?...}` trong `.env`, **chưa có** biến `AUTH_SECRET` hay `AUTH_MODE`.
- **CLI (`src/agentic_rag/cli.py:L128–130`):**
  - Chạy cục bộ trên terminal với `--user`, gọi trực tiếp `AgenticRAG.ask(...)` (không đi qua `app.py`).
- **Tests hiện có (`tests/test_demo_and_api.py:L20–34`, `tests/test_api_extras.py:L24–80`):**
  - Gọi `TestClient(api.app)` trực tiếp với `headers={"X-User-Id": "SV001"}` / `"SV002"` / `"SV999"` mà không gửi JWT hay bật `AUTH_MODE=dev_header`.

---

## 3. Phát hiện xung đột / điểm cần lưu ý với Quyết định Kiến trúc

| # | Điểm phát hiện | Chi tiết trong codebase hiện tại | Đề xuất phương án xử lý (không đổi quyết định đã chốt) |
|---|---|---|---|
| **1** | **Chưa có thư viện JWT trong `requirements.txt` / `pyproject.toml`** | `requirements.txt` và `pyproject.toml` không cài `PyJWT` hay `python-jose`. Quy tắc dự án hạn chế tự ý thêm dependency. | Implement **JWT HS256 bằng thư viện chuẩn Python** (`hmac`, `hashlib`, `base64`, `json`, `time`) trong `src/agentic_rag/auth.py` (~60 dòng, hỗ trợ chuẩn `alg=HS256`, `exp`, `iat`, `sub`, `roles`, `department`, constant-time `hmac.compare_digest`). Không cần thêm package ngoài. |
| **2** | **Tương tác giữa `API_KEY` hiện có và `JWT` mới** | `deploy/docker-compose.prod.yml:L31` bắt buộc `API_KEY`. `app.py` dùng `_check_key(x_api_key)`. | Xác định rõ vai trò: ở `AUTH_MODE=jwt`, danh tính bắt buộc lấy từ `Authorization: Bearer <jwt>` (không lấy từ `X-User-Id`). Nếu `API_KEY` vẫn được cấu hình, có thể giữ là lớp bảo vệ gateway bổ sung tùy chọn hoặc thay thế bằng `AUTH_SECRET` trong `.env` prod khi chuyển sang M1 (cần thống nhất khi duyệt M1-001). |
| **3** | **Test & UI hiện tại phụ thuộc `X-User-Id`** | `test_demo_and_api.py` và `test_api_extras.py` dùng `X-User-Id`; `frontend/index.html` gửi `X-User-Id`. | Khi triển khai M1-001: (a) Test cũ chỉ chạy qua `dev_header` khi bật rõ `monkeypatch.setenv("AUTH_MODE", "dev_header")` trong fixture, **hoặc** nâng cấp test sang helper cấp JWT thật để test đúng luồng production; (b) Mặc định `AUTH_MODE` là `"jwt"` (fail-closed nếu thiếu `AUTH_SECRET` ngoài dev), tuyệt đối không mặc định `"dev_header"`. |
| **4** | **Thứ tự chạy `rate_limit` trước `auth`** | `app.py` dùng `dependencies=[Depends(rate_limit)]` và `ratelimit.py` đọc raw `request.headers["x-user-id"]`. | Cho `rate_limit` phụ thuộc vào `Principal` (hoặc tách pre-auth IP rate limit + post-auth `principal.user_id` rate limit) để không bao giờ tin header thô làm khóa bucket. |
| **5** | **Chính sách phiên ẩn danh (`anonymous`)** | Hiện `/chat` cho phép không gửi `X-User-Id` (chỉ hỏi RAG công khai, không tra hồ sơ SV). | Cần chốt rõ ở thiết kế M1-001: ở `AUTH_MODE=jwt`, mọi endpoint `/chat*`, `/pending`, `/confirm` có **bắt buộc** JWT hợp lệ (401 nếu thiếu) hay cho phép anonymous cho RAG công khai (nhưng không có `user_id` và vẫn cô lập session)? Khuyến nghị cho Enterprise: **bắt buộc JWT** cho toàn bộ API nghiệp vụ (trừ `/health` và `/auth/*` nếu có). |

---

## 4. Ranh giới thiết kế mục tiêu cho `M1-001` (`auth.py` + `app.py`)

- **Đối tượng `Principal` (immutable dataclass):**
  - `user_id: str` (từ claim `sub`)
  - `roles: tuple[str, ...]` (mặc định `("student",)`, lấy từ claim `roles` đã xác thực)
  - `department: str | None = None` (từ claim `dept`)
  - `auth_method: str` (`"jwt"` | `"dev_header"`)
- **Cấu hình môi trường:**
  - `AUTH_MODE`: `"jwt"` (mặc định an toàn) | `"dev_header"` (chỉ cho dev/test, từ chối khởi động hoặc trả 500/401 nếu cố dùng khi `ENV=production` hoặc `APP_ENV=prod`).
  - `AUTH_SECRET`: Khóa bí mật HMAC cho HS256 (tối thiểu 32 ký tự khi ở mode `jwt`; nếu thiếu khi kiểm tra JWT → fail-closed).
  - `AUTH_ISSUER` / `AUTH_AUDIENCE` (tùy chọn kiểm tra `iss`/`aud`).
- **Nguyên tắc Fail-Closed:**
  - Thiếu `Authorization: Bearer ...`, sai định dạng, sai chữ ký, hết hạn `exp`, thiếu `sub` → trả `401 Unauthorized` với format lỗi chuẩn `{"error": {"code": "HTTP_401", "message": ...}}`.
  - Trong `AUTH_MODE=jwt`, mọi header `X-User-Id` hoặc `X-Roles` do client gửi bị **bỏ qua hoàn toàn**.

---

## 5. Đề xuất bước tiếp theo

Đã hoàn tất kiểm tra hiện trạng **M1-001**. Xin xác nhận của bạn về 2 điểm trước khi sang bước thiết kế chi tiết & triển khai M1-001:
1. Đồng ý dùng **JWT HS256 bằng stdlib Python** (`hmac` + `hashlib` + `base64`) để không thêm dependency ngoài?
2. Ở chế độ `AUTH_MODE=jwt` (mặc định), các endpoint `/chat`, `/chat/stream`, `/pending`, `/confirm` sẽ **bắt buộc có JWT hợp lệ** (trả `401` nếu thiếu token) — bạn có đồng ý không hay vẫn cần cho phép anonymous chat?
