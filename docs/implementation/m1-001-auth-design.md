# M1-001 — Authentication & Principal: Implementation Design

**Ngày lập:** 2026-12-14  
**Trạng thái:** Design Review — **Chưa chỉnh sửa source code, chưa cài package, chờ phê duyệt**.  
**Tham chiếu:** [m1-001-auth-inspection.md](file:///c:/Users/Admin/PycharmProjects/agentic-rag/docs/implementation/m1-001-auth-inspection.md)

---

## 1. Mục tiêu & Phạm vi M1-001

- Xây dựng `src/agentic_rag/auth.py` với `Principal` làm đối tượng danh tính đáng tin cậy duy nhất ở tầng HTTP API.
- Dùng **PyJWT** với thuật toán **HS256** (strict allowlist `algorithms=["HS256"]`).
- Áp dụng chính sách mặc định `AUTH_MODE=jwt` (fail-closed): `/health` công khai; `/chat`, `/chat/stream`, `/pending`, `/confirm` bắt buộc JWT hợp lệ.
- **Không mở rộng** sang M1-002 (RBAC matrix), M1-003 (Cache scope), hay các milestone khác trong task này.

---

## 2. Dependency & Cấu hình Môi trường

### 2.1. Dependency mới (cần duyệt khi triển khai)
- Thêm **`PyJWT>=2.8,<3`** vào:
  - `requirements.txt`
  - `pyproject.toml` (trong `dependencies` hoặc `api` optional-dependencies; khuyến nghị đưa vào `api` + `requirements.txt` để Docker và CI cài tự động).
- **Không** tự viết JWT parser hoặc hàm verify chữ ký bằng stdlib.

### 2.2. Biến môi trường
| Biến | Mặc định | Bắt buộc ở `jwt`? | Mô tả |
|---|---|---|---|
| `AUTH_MODE` | `jwt` | Có | `jwt` (mặc định an toàn) hoặc `dev_header` (chỉ cho dev/test cô lập). |
| `AUTH_SECRET` | *(trống)* | **Có** | Khóa bí mật HMAC cho HS256 (tối thiểu 32 byte/ký tự). Đọc qua `os.getenv("AUTH_SECRET")`, **không** hardcode hay commit. |
| `AUTH_ISSUER` | *(trống / cấu hình rõ)* | **Có** | Giá trị `iss` hợp lệ của hệ thống cấp token (ví dụ `campusops-auth`). |
| `AUTH_AUDIENCE` | *(trống / cấu hình rõ)* | **Có** | Giá trị `aud` hợp lệ cho API này (ví dụ `campusops-api`). |
| `APP_ENV` | `development` | Khuyến nghị | Nếu `APP_ENV` là `prod` / `production` mà `AUTH_MODE=dev_header`, ứng dụng **từ chối** tin tưởng dev header (fail-closed / raise `RuntimeError` khi khởi động). |

> **Lưu ý về `API_KEY` hiện tại:** `API_KEY` có thể giữ là lớp kiểm tra gateway tùy chọn bổ sung nếu được đặt, nhưng **không** thay thế JWT và **không** mang danh tính người dùng. Ở `deploy/docker-compose.prod.yml`, cần bổ sung `AUTH_SECRET`, `AUTH_ISSUER`, `AUTH_AUDIENCE`, `AUTH_MODE=jwt`.

---

## 3. Phân tích cơ chế cấp JWT cho Frontend

1. **Hiện trạng codebase (Verified):**
   - Kiểm tra [app.py](file:///c:/Users/Admin/PycharmProjects/agentic-rag/src/agentic_rag/app.py) xác nhận hệ thống **chưa có** endpoint `/auth/login` hay `/auth/token`.
2. **Kiến trúc M1-001 (Resource Server — chỉ Verify Token):**
   - Trong phạm vi M1-001, `agentic-rag` đóng vai trò **Resource Server**: **chỉ xác thực JWT** do **Authentication Service / Identity Provider (IdP) bên ngoài** phát hành bằng chung `AUTH_SECRET`, `AUTH_ISSUER`, `AUTH_AUDIENCE`.
   - **Không** tự xây dựng login/password store/token issuance endpoint trong M1-001 để tránh mở rộng phạm vi trái phép và tránh tự quản lý mật khẩu người dùng khi chưa được phê duyệt.
3. **Cách Frontend (`frontend/index.html`) lấy và gửi token trong M1-001:**
   - **Production / Staging:** Người dùng đăng nhập tại Authentication Service của trường/doanh nghiệp → nhận JWT → truyền vào ứng dụng (hoặc dán vào ô **Bearer Token** trong bảng Cài đặt của `frontend/index.html` để thử nghiệm). Frontend gửi qua header `Authorization: Bearer <token>`.
   - **Development / Testing cục bộ:**
     - Cung cấp một hàm/script tiện ích nội bộ (chỉ dùng trong dev/test, ví dụ `scripts/dev_token.py` hoặc helper `issue_token(...)` trong test fixture) để sinh JWT HS256 hợp lệ với `AUTH_SECRET` cục bộ, giúp lập trình viên dán nhanh vào UI hoặc chạy `curl` / `pytest`.
     - Hoặc bật tường minh `AUTH_MODE=dev_header` trong môi trường cô lập khi chạy test cũ chưa chuyển sang JWT.

---

## 4. Thiết kế Chi tiết Module & API Contract

### 4.1. `src/agentic_rag/auth.py` (File mới)

```python
@dataclass(frozen=True)
class Principal:
    user_id: str
    roles: tuple[str, ...] = ("student",)
    department: str | None = None
    auth_method: str = "jwt"  # "jwt" | "dev_header"
```

**Hàm `decode_jwt(token: str) -> Principal`:**
- Kiểm tra cấu hình fail-closed: nếu thiếu `AUTH_SECRET`, `AUTH_ISSUER`, hoặc `AUTH_AUDIENCE` → raise `HTTPException(401, ...)` (hoặc `500` cấu hình lỗi; trả `401` không rò chi tiết secret).
- Gọi `jwt.decode(...)` của **PyJWT**:
  ```python
  payload = jwt.decode(
      token,
      secret,
      algorithms=["HS256"],           # STRICT allowlist: chặn none, HS384, HS512, RS256...
      issuer=expected_issuer,
      audience=expected_audience,
      options={
          "require": ["exp", "iss", "aud", "sub"],
          "verify_signature": True,
          "verify_exp": True,
          "verify_iss": True,
          "verify_aud": True,
      },
  )
  ```
- Kiểm tra thêm claim bắt buộc:
  - `sub` phải là `str` khác rỗng sau `.strip()`.
  - `roles` (nếu có) phải là `list[str]` hoặc `str` hợp lệ; nếu không có trong token mặc định `("student",)`.
  - `dept` (tùy chọn) là `str | None`.
- Bắt mọi `jwt.InvalidTokenError` (bao gồm `ExpiredSignatureError`, `InvalidSignatureError`, `InvalidAlgorithmError`, `InvalidIssuerError`, `InvalidAudienceError`, `MissingRequiredClaimError`) → trả `HTTPException(401, "Token không hợp lệ hoặc đã hết hạn")`.

**FastAPI Dependency `get_principal(request: Request) -> Principal`:**
- Đọc `AUTH_MODE` (`"jwt"` mặc định).
- Nếu `AUTH_MODE == "dev_header"`:
  - Nếu `APP_ENV` thuộc `("prod", "production")` → chặn cứng (raise `RuntimeError` / `HTTPException(500)`).
  - Đọc `X-User-Id`; nếu thiếu → `401`. Không tự ý nâng quyền từ header lạ nếu không cấu hình rõ.
- Nếu `AUTH_MODE == "jwt"`:
  - **Tuyệt đối không đọc `X-User-Id`**, **không fallback** khi JWT thiếu hoặc sai.
  - Yêu cầu header `Authorization: Bearer <token>`. Thiếu hoặc sai prefix `Bearer ` → `401`.
  - Trả về `Principal` từ `decode_jwt(token)`.

### 4.2. API Contract (`src/agentic_rag/app.py`)

| Endpoint | Auth Requirement | Status Codes |
|---|---|---|
| `GET /health` | Public (không cần JWT) | `200` |
| `POST /chat` | Bắt buộc JWT (`Depends(get_principal)`) | `200`, `401` (thiếu/sai JWT), `403` (session thuộc user khác), `429` |
| `POST /chat/stream` | Bắt buộc JWT (`Depends(get_principal)`) | `200` (SSE), `401`, `403`, `429` |
| `GET /pending` | Bắt buộc JWT (`Depends(get_principal)`) | `200`, `401` |
| `POST /confirm` | Bắt buộc JWT (`Depends(get_principal)`) | `200`, `401`, `403`/`404` |

**Thay đổi thứ tự Rate Limit & Identity:**
- Tạo dependency `enforce_rate_limit(principal: Principal = Depends(get_principal), request: Request = ...)` (hoặc dùng `rate_limit` sau khi đã xác thực `Principal`) để `client_key` dùng `f"user:{principal.user_id}"` đã xác thực thay vì đọc raw `X-User-Id` header.

---

## 5. Danh sách File dự kiến thay đổi khi triển khai M1-001

1. **`requirements.txt` & `pyproject.toml`**: Thêm `PyJWT>=2.8,<3`.
2. **`src/agentic_rag/auth.py`** *(mới)*: `Principal`, `decode_jwt`, `get_principal`.
3. **`src/agentic_rag/app.py`**: Thay `x_user_id: str | None = Header(...)` ở `/chat`, `/chat/stream`, `/pending`, `/confirm` bằng `principal: Principal = Depends(get_principal)`; bỏ tin tưởng raw `X-User-Id`.
4. **`src/agentic_rag/ratelimit.py`**: Cập nhật `client_key(request, user_id=...)` để ưu tiên `user_id` đã xác thực từ `Principal`, không đọc raw `x-user-id` khi ở mode `jwt`.
5. **`.env.example` & `deploy/docker-compose.prod.yml` & `docker-compose.yml`**: Bổ sung tài liệu/biến `AUTH_MODE`, `AUTH_SECRET`, `AUTH_ISSUER`, `AUTH_AUDIENCE`.
6. **`frontend/index.html`**: Thêm ô nhập **Bearer Token (JWT)** trong panel Cài đặt (gửi `Authorization: Bearer ...`), hiển thị hướng dẫn rõ khi gặp `401`.
7. **`scripts/dev_token.py`** *(tùy chọn cho dev)*: Script nhỏ dùng PyJWT tạo token test cục bộ từ `AUTH_SECRET` trong `.env`.
8. **Tests**:
   - Cập nhật `tests/test_demo_and_api.py`, `tests/test_api_extras.py` dùng JWT hợp lệ (qua helper fixture dùng PyJWT).
   - Tạo mới `tests/test_auth.py` (security & regression tests).

---

## 6. Kế hoạch Test (`tests/test_auth.py` & API tests)

### 6.1. Unit & Security Regression Tests (`tests/test_auth.py`)
1. **Valid JWT HS256**: Token hợp lệ với đủ `sub`, `exp`, `iss`, `aud`, `roles` → giải mã đúng `Principal`.
2. **Missing token**: Thiếu `Authorization` header hoặc sai format (`Basic ...`) → `401`.
3. **Invalid signature**: Token ký bằng secret khác → `401`.
4. **Expired token**: Token có `exp` trong quá khứ → `401`.
5. **Wrong issuer / audience**: `iss` hoặc `aud` không khớp `AUTH_ISSUER` / `AUTH_AUDIENCE` → `401`.
6. **Missing required claims**: Thiếu `sub`, `exp`, `iss`, hoặc `aud` → `401`.
7. **Algorithm rejection**:
   - Token `alg=none` (unsigned) → `401`.
   - Token ký bằng `HS384` / `HS512` (hoặc header `RS256` key confusion) → bị từ chối `401`.
8. **No fallback to `X-User-Id`**: Gửi `X-User-Id: SV001` kèm token sai hoặc không kèm token ở `AUTH_MODE=jwt` → vẫn `401`; gửi JWT `sub=SV001` kèm header `X-User-Id: SV002` → hệ thống chỉ dùng `SV001`.
9. **`dev_header` guard**: `AUTH_MODE=dev_header` hoạt động ở môi trường dev/test cô lập, nhưng bị chặn khi `APP_ENV=production`.

### 6.2. Integration Tests (`test_demo_and_api.py`, `test_api_extras.py`)
- `/health` vẫn trả `200` không cần token.
- `/chat`, `/chat/stream`, `/pending`, `/confirm` hoạt động đầy đủ với JWT của `SV001`, từ chối truy cập session/action của `SV002` với `403`/`404`.
- Rate limit hoạt động theo `principal.user_id` đã xác thực (không bypass được bằng cách đổi `X-User-Id`).

---

## 7. Trạng thái & Chờ phê duyệt

Đã cập nhật thiết kế chi tiết cho **M1-001** theo đầy đủ các ràng buộc (PyJWT, strict HS256 allowlist, `AUTH_MODE=jwt` mặc định, chỉ verify token từ external IdP, chưa đụng vào M1-002 RBAC).  
**Chưa sửa source code.** Vui lòng xác nhận nếu bạn đồng ý với thiết kế này để mình bắt đầu triển khai M1-001 theo quy trình 7 bước.
