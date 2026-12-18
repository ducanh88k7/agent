# M1-001 — Authentication & Principal: Implementation Design

**Ngày:** 2026-12-14  
**Repository:** `C:\Users\Admin\PycharmProjects\agentic-rag`, branch `main`  
**Trạng thái:** DESIGN ONLY — chờ người dùng duyệt; chưa sửa source/tests/frontend/config, chưa cài package, chưa chạy test, chưa commit.  
**Phân loại kết luận:** `VERIFIED` = thấy trực tiếp trong source/config/tests; `INFERRED` = suy luận từ luồng hiện tại; `PROPOSED` = thiết kế cần duyệt.

**Quyết định cuối cùng:** Các DEC-001…DEC-007 được người dùng phê duyệt ngày 2026-12-14 là nguồn quyết định. Phần dưới áp dụng các DEC đó; các câu hỏi thiết kế đã giải quyết được thay bằng điều kiện vận hành còn lại.

## 1. Executive Summary

### Kết luận chính

- **VERIFIED:** API hiện chưa xác thực danh tính bằng token. `/chat`, `/chat/stream`, `/pending` và `/confirm` lấy `X-User-Id` trực tiếp từ request. `API_KEY` là kiểm tra tùy chọn, chia sẻ một khóa chung và không tạo `Principal` hay role.
- **VERIFIED:** Không tìm thấy `auth.py`, JWT package, login/token endpoint, OAuth/OIDC client, hoặc tích hợp identity provider trong source hiện hành. Frontend nhập `X-User-Id`/`X-Api-Key`; tests API cũng gửi raw `X-User-Id`.
- **VERIFIED:** Production Compose bắt buộc `API_KEY`, nhưng không khai báo `AUTH_MODE`, `AUTH_SECRET`, `AUTH_ISSUER` hoặc `AUTH_AUDIENCE`.
- **VERIFIED:** `API_KEY`/`X-Api-Key` cũng là ưu tiên đầu tiên của rate-limit bucket; source hiện không có service-to-service caller nào sử dụng key này.
- **PROPOSED:** Thêm `Principal` immutable và FastAPI dependency xác thực Bearer JWT bằng **PyJWT**, thuật toán allowlist đúng `HS256`, kiểm signature, `exp`, `iss`, `aud`, `sub` và kiểu claim. JWT mode không đọc/fallback sang `X-User-Id` hay role header.
- **PROPOSED:** `AUTH_MODE=jwt` mặc định và fail-closed. Chỉ cho `AUTH_MODE=dev_header` khi `APP_ENV` được đặt rõ là development/test; production phải từ chối chế độ này ngay lúc khởi động.
- **PROPOSED:** M1-001 chỉ xác thực, không thêm RBAC/`require_role`; M1-002 quyết định authorization. `/health` public; bốn endpoint nghiệp vụ bắt buộc JWT theo quyết định đã chốt.
- **DEC-002:** chỉ triển khai verification; hiện chưa có external identity provider; không tạo login/token issuance endpoint. Vì chưa có issuer, production **chưa sẵn sàng** phục vụ người dùng thật.
- **DEC-004:** không dùng `API_KEY` cho browser, user identity hoặc limiter identity. Không thấy service-to-service use case trong source; thiết kế loại bỏ `_check_key` và yêu cầu `API_KEY` khỏi user HTTP endpoints/production Compose.
- **DEC-007 / additional review:** pre-auth rate limit dùng peer IP. `X-Forwarded-For` chỉ được chấp nhận khi immediate peer đã được xác thực là proxy tin cậy; `TRUST_PROXY=1` đơn lẻ không đủ.

### Phạm vi

Thiết kế này chỉ bao gồm M1-001 — Authentication & Principal. Dù roadmap cũ gộp session/cache isolation và M1-002 RBAC vào Milestone M1 lớn hơn, task handoff hiện tại chia riêng M1-002 đến M1-006. Vì vậy tài liệu không thiết kế lại session store, cache scope, rate-limit policy, role matrix hoặc persistence workflow.

## 2. Verified Current Architecture

### 2.1 Luồng HTTP hiện tại

`src/agentic_rag/app.py` tạo FastAPI app ở module scope, CORS cho phép mọi header, khởi tạo session store/rate limiter/pending action store toàn cục. `rate_limit(request)` gọi `client_key(request)` trước khi endpoint chạy ở các route được gắn dependency.

| Endpoint | Hiện trạng đã xác minh |
|---|---|
| `GET /health` | Public, không gắn auth hoặc rate-limit dependency. |
| `POST /chat` | Có rate-limit dependency; nhận `x_user_id` và `x_api_key`; gọi `_check_key`; lấy session bằng raw ID; truyền ID vào `engine().ask`, confirmation callback, pending action listing. |
| `POST /chat/stream` | Cùng mô hình raw header; stream tiếp tục dùng `x_user_id` làm identity. |
| `GET /pending` | Nhận raw headers; yêu cầu `X-User-Id` thủ công; kiểm tra API key; hiện không gắn rate limiter. |
| `POST /confirm` | Có rate-limit dependency; nhận raw headers; kiểm tra API key; xác nhận PendingAction theo raw user ID. Nếu write tools tắt thì trả 404 trước kiểm tra user ID hiện tại. |

`_check_key()` hiện chỉ so `X-API-Key` với env `API_KEY` khi env đó có giá trị; nếu env trống thì bỏ qua. Đây là shared service key tùy chọn, không phải user authentication. Theo DEC-004, sẽ bỏ kiểm tra này khỏi browser/user endpoints; source chưa chứng minh use case service-to-service.

### 2.2 Identity đi vào domain

- `AgenticRAG.ask()` / `ask_stream()` nhận `user_id` dạng chuỗi, tạo `ToolContext(user_id=...)` và đặt identity cho trace.
- `get_student_record` lấy hồ sơ theo `ToolContext.user_id`; hiện ID này trực tiếp bắt nguồn từ `X-User-Id` ở API path.
- `SessionStore.get()` nếu tìm thấy session đã tồn tại thì trả session mà không kiểm tra owner bên trong store. API hiện so sánh `session.user_id != x_user_id` ở route `/chat` và `/chat/stream`; hai giá trị `None` có thể bằng nhau, nên anonymous session path chưa tạo một identity boundary đáng tin cậy. Ownership hardening thuộc M1-003; M1-001 bắt buộc danh tính API không còn anonymous.
- `PendingActions` ràng buộc `user_id` khi list/take, nhưng độ tin cậy hoàn toàn phụ thuộc caller truyền đúng ID đã xác thực.

### 2.3 Rate limit

`src/agentic_rag/ratelimit.py::client_key()` ưu tiên raw `X-Api-Key`, rồi raw `X-User-Id`, sau đó `X-Forwarded-For` nếu `TRUST_PROXY=1`, nếu không thì socket IP. Dependency chạy trước endpoint auth/key check, nên header tự khai có thể chọn bucket. Rate limit mặc định tắt, lưu bucket trong process. **Hiện trạng cần xử lý:** `TRUST_PROXY=1` không kiểm tra `request.client.host` có phải proxy được tin cậy hay không; client gọi trực tiếp có thể tự gửi XFF để đổi bucket. M1-001 dùng socket peer IP mặc định; chỉ dùng forwarded chain khi peer thuộc proxy allowlist và proxy đã sanitize header. Quota/storage/policy hoàn chỉnh vẫn thuộc M1-005.

### 2.4 Frontend, tests, dependencies, deployment

- `frontend/index.html`: có ô User ID (ví dụ SV001) và API key; helper `headers()` gửi `X-User-Id` và `X-Api-Key`. Không có Bearer token, login UI hoặc auth client.
- `tests/test_demo_and_api.py`, `tests/test_api_extras.py`, `tests/js/console_smoke.js`: kiểm tra các request mang `X-User-Id`; API test hiện không cần JWT.
- `pyproject.toml`: chưa có PyJWT/JWT library. FastAPI nằm trong extra `api`; `requirements.txt` có FastAPI và các dependency chạy ứng dụng.
- `deploy/docker-compose.prod.yml`: yêu cầu `API_KEY`, `DB_PASSWORD`, `DOMAIN`; chưa khai báo auth JWT vars. `docker-compose.yml` dev cho phép `API_KEY` trống. Không tìm thấy service-to-service caller cần API_KEY.
- `.env.example` không có cấu hình auth JWT. Tài liệu này không đọc `.env` hoặc giá trị secret.
- `src/agentic_rag/cli.py` gọi `AgenticRAG` trực tiếp từ process CLI; nó không đi qua HTTP authentication. M1-001 bảo vệ API boundary, không biến CLI local thành HTTP principal.

### 2.5 Hệ thống cấp token

- **VERIFIED:** Không có `/login`, `/auth/login`, `/auth/token`, token endpoint, password/user account store, OAuth/OIDC callback, `jwks_uri`, `AUTH_SECRET`, `AUTH_ISSUER`, `AUTH_AUDIENCE` hay thư viện JWT trong source/config đã rà.
- **VERIFIED:** `API_KEY` là một khóa chung, không có thông tin issuer/user/role. Không tìm thấy service-to-service use case; theo DEC-004 loại bỏ khỏi browser auth, user identity, limiter identity và production requirement.
- **INFERRED:** Chưa có bằng chứng một external IdP đang được tích hợp; việc dự án hướng tới trường đại học không chứng minh trường cụ thể có IdP/token issuer sẵn sàng cho dự án.

### 2.6 Tài liệu đã đọc và điểm bất đồng

- Đã đọc `docs/audit/independent-codebase-audit.md`, `product-gap-analysis.md`, `target-improvement-roadmap.md`, `docs/implementation/m0-003-budget-design.md`, `docs/implementation/m1-001-auth-inspection.md` và tài liệu untracked đang tồn tại `docs/implementation/m1-001-auth-design.md`.
- Inspection ban đầu mô tả raw headers, endpoint API key, rate limiter, UI/tests và Compose đúng với source hiện tại.
- **Sai với quyết định hiện hành:** Inspection đề xuất tự triển khai JWT bằng Python stdlib. DEC-001 yêu cầu PyJWT và cấm tự viết JWT. Tài liệu untracked `m1-001-auth-design.md` đã cập nhật PyJWT. DEC-002 chốt verification-only và chưa có issuer; không giả định issuer chia sẻ `AUTH_SECRET` đã tồn tại.
- Roadmap cũ cho phép HS256/RS256/JWKS, và gom Session/Cache Isolation, Rate Limit, `require_role` vào Milestone M1. Handoff hiện tại cố định HS256, tách M1-002…M1-006; các lựa chọn cũ không ghi đè phạm vi mới.
- Inspection/design cũ đề xuất `roles` mặc định `("student",)` và đọc role/dept claim. Design hiện tại **không** đưa default role hay role authorization vào M1-001; tránh cấp mặc định quyền nghiệp vụ. Role mapping/policy cần được quyết định trong M1-002. Nếu token có role claim thì chỉ issuer đã xác thực mới có thể ký claim đó, nhưng API không dùng claim để cấp quyền trong task này.

## 3. Security Problems

1. **Raw identity spoofing — VERIFIED:** người gọi có thể chọn `X-User-Id`, làm API/tool xử lý danh tính người khác.
2. **API key không phải user identity — VERIFIED:** nếu `API_KEY` trống thì `_check_key` bỏ qua; nếu có thì mọi caller chia sẻ một giá trị, không xác định subject.
3. **Session anonymous ambiguity — VERIFIED:** raw identity không đáng tin, còn anonymous IDs có thể bằng `None`; owner enforcement hiện ở API và không có JWT gate. Cách sửa persistence/session ownership chi tiết thuộc M1-003.
4. **Rate-limit key spoof — VERIFIED:** raw `X-User-Id`/`X-Api-Key` có thể chọn bucket khác; phân tán rate limit không thuộc M1-001.
5. **Frontend gửi credential giả lập — VERIFIED:** UI và smoke tests hiện mang `X-User-Id`.
6. **Production config chưa yêu cầu JWT — VERIFIED:** Compose prod có thể khởi động với shared API key mà không có principal/auth configuration.
7. **Role overreach — PROPOSED boundary:** không đọc role từ header hoặc mặc định `student`. M1-001 chỉ trả identity đã được xác thực; M1-002 chịu trách nhiệm authorization/RBAC.
8. **Issuance gap — VERIFIED/INFERRED:** hiện không có nguồn hợp lệ để phát token cho người dùng. Chỉ thêm verifier mà không chọn issuer khiến `AUTH_MODE=jwt` fail-closed đúng về security nhưng chưa có user login flow.

## 4. Target Architecture

### 4.1 Request boundary

`/health` public. Bốn endpoint nghiệp vụ dùng chung một dependency `get_principal()`; dependency xác thực token trước khi handler dùng session, tool, pending action hoặc business data. JWT invalid/missing không fallback sang raw headers.

```mermaid
flowchart LR
    Client[Browser / API client] -->|Authorization: Bearer JWT| Auth[FastAPI get_principal]
    Auth -->|PyJWT: HS256 signature + exp + iss + aud + claims| Principal[Immutable Principal]
    Principal --> API[HTTP route / application boundary]
    API --> Session[SessionStore]
    API --> Agent[AgenticRAG / ToolContext]
    API --> Pending[PendingActions]
    Auth -. invalid / missing .-> E401[401 Unauthorized]
    RoleCheck[M1-002 authorization] -. not implemented in M1-001 .-> E403[403 Forbidden]
    Health[/health/] --> Public[Public handler]
```

### 4.2 Principal structure

**PROPOSED minimal M1-001 shape:**

```python
@dataclass(frozen=True)
class Principal:
    user_id: str           # student account ID mapped by trusted issuer to `sub`
    issuer: str | None     # verified `iss`; dev mode has no JWT issuer
    auth_method: Literal["jwt", "dev_header"]
```

`user_id` represents the trusted subject key for existing call sites, not a value copied from request header. DEC-003 fixes the MVP issuer contract: the trusted issuer maps `sub` to a student account ID such as `SV001`; the API never derives `sub` from client data. No `roles` default, `permissions`, or `department` is introduced in M1-001. Keep the type immutable and as the single identity interface; M1-002 may extend it with issuer-verified role/permission claims and authorization policy after its own design review.

**VERIFIED / DEC-003:** current student repository expects keys like `SV001`; no mapping table/service exists. For the MVP, the trusted token issuer must map `sub` to that student account ID. Do not accept `student_id` from an unsigned request field/header or infer it from display data. Production rollout still requires a real trusted issuer, which is not currently available.

### 4.3 Verification requirements

Use PyJWT (`jwt.decode`) with:

- `algorithms=["HS256"]` only; never trust token header to choose algorithm/key type.
- Signature verification enabled.
- `exp`, `iss`, `aud`, `sub` required; expected issuer/audience loaded from server config and verified.
- `sub` must be a non-empty, non-whitespace string without leading/trailing whitespace; reject non-string/empty values. `iss` must be a string and equal the configured issuer. `aud` must be a valid string or non-empty list of strings and satisfy configured audience verification. `exp` must be a valid numeric NumericDate and unexpired. Validate `nbf` and `iat` types/time semantics if present.
- Catch PyJWT token exceptions and return one non-sensitive 401 response. Do not echo token, signature, secret, or parser detail.
- Invalid/missing auth configuration is a server configuration failure (fail startup or generic 500), not a 401 token error and not a fallback to development header.

Required claims agreed here are `exp`, `iss`, `aud`, `sub`. The claim contract and case/normalization of issuer/audience must be fixed by the chosen issuer before deployment.

**AUTH_SECRET strength and failure policy:** require a nonblank secret of at least 32 UTF-8 bytes, reject known placeholders, and fail startup in `AUTH_MODE=jwt` when missing/short/placeholder. A length check cannot prove entropy; ops must generate >=256 bits with a cryptographic random generator. Do not log the value or include it in config repr/errors. Tests cover blank, missing, too short and placeholder configuration without printing the value.

**Credential ambiguity:** in JWT mode, `Authorization: Bearer` is the sole identity source. For a valid Bearer token accompanied by `X-User-Id` (matching or conflicting), reject the ambiguous legacy identity header with 400 before business logic; with missing/invalid Bearer, return 401 even if `X-User-Id` is present. Never pick an identity by header precedence. `X-API-Key` is not interpreted as identity or limiter identity.

### 4.4 Authentication and authorization boundaries

- **Authentication (M1-001):** establish a verified `Principal`; 401 for missing, malformed, invalid, expired or wrong-issuer/audience token.
- **Authorization (M1-002):** evaluate roles/permissions and return 403 when a verified principal lacks permission. No `require_role` is implemented here.
- Existing `/chat` session-owner 403 is an ownership check, not RBAC; session-store ownership redesign remains M1-003. `/confirm` currently hides unknown/wrong-owner action as 404; preserve that behavior unless M1-003 or an approved API contract changes it.

## 5. JWT Issuance Decision Analysis

No issuance option can be claimed as existing. M1-001 should not create one without approval.

| Option | Security | Complexity / maintenance | Frontend fit | Compatibility with confirmed HS256 |
|---|---|---|---|---|
| **1. Verify JWT from external IdP only** | Avoids app-managed passwords. Trust depends on selecting and securing a real issuer. **HS256 means the issuer and API share a signing secret; every verifier that holds it can also mint tokens.** | Low in this repo after issuer contract exists; requires issuer configuration, onboarding, token claims, rotation and operational ownership outside repo. | Requires existing IdP login/SSO and a supported handoff/token audience. None exists today; manual Bearer input can support a controlled integration test but is not a login UX. | Works only if chosen issuer can issue HS256 tokens and securely share the same secret. Most OIDC provider integrations commonly expose asymmetric JWKS; that does not satisfy the fixed HS256 decision. |
| **2. Build local login + JWT issuance** | Adds password handling, password reset, brute-force controls, MFA/session lifecycle, user enrollment, account recovery, signing key protection and revocation concerns. A token endpoint accepting arbitrary `user_id` would be a critical impersonation vulnerability. | High; no current user DB, credential store, registration/admin provisioning or account recovery exists. | Can power UI login only after a full account lifecycle and safe password UX are designed. | Native fit for HS256, but needs one issuer service that signs; API and issuer sharing secret still makes secret custody important. |
| **3. Trusted upstream gateway/issuer or operator-mediated issuance** | A dedicated trusted service can authenticate users and issue only scoped short-lived JWTs. Offline/operator token minting is acceptable for a restricted demo only if keys and operator access are controlled; not user login. | Medium outside this repo; no gateway auth provider exists in current Compose. Adds deployment dependency and operational handoff. | Gateway SSO can later provide Bearer token. Operator-issued/manual token is only a temporary pilot/dev experience. | Can use HS256 if issuer is explicitly trusted to hold signing secret. A Caddy reverse proxy alone is not an identity issuer. |
| **4. Standard OIDC provider using RS256/ES256 + JWKS** | Verifier can hold public keys rather than shared signing secret; strong production separation and key rotation. | Moderate; add algorithm/key retrieval policy, cache/refresh, issuer configuration. PyJWT supports algorithms/key objects but JWKS support/config needs separate consideration. | Best fit for standard SSO/browser flow. | **Conflicts with confirmed HS256-only decision.** Not adopted unless the user explicitly changes that decision in an architecture review. |

### Final decision — DEC-002

**DECIDED:** CampusOps API is a **verification-only Resource Server**. Do not add `/login`, `/auth/login`, `/token`, local credential storage, or token issuance in M1-001. No external identity provider exists today; therefore implementation/testing can proceed with PyJWT and test-only tokens, but production is **not ready for real users** until a trusted HS256 issuer and secure secret distribution are selected and integrated operationally. Do not silently switch to RS256/JWKS; that requires a separate architecture decision.

Unit tests may create JWT with PyJWT and a non-production test secret. `dev_header` is only an explicit isolated dev/test mode and is never a fallback after invalid JWT. Do not add a token-minting script or general issuance utility in M1-001.

## 6. Principal Design

1. `Principal` is a frozen, typed object constructed only by the auth dependency after successful verification, or by the explicitly enabled `dev_header` branch.
2. In JWT mode, `Principal.user_id` comes from validated `sub`; `issuer` comes from verified `iss`; `auth_method="jwt"`.
3. `X-User-Id`, `X-Roles`, query/body `user_id`, and claims not issued by the trusted signer never become identity/authorization input. In JWT mode, reject a request that also includes raw `X-User-Id` (400) so legacy and Bearer identities cannot be confused; raw header alone or invalid JWT remains 401.
4. In development header mode, only `X-User-Id` may supply a non-empty development identity. It does not grant a role; any role-like header is ignored.
5. FastAPI endpoints receive `Principal` through `Depends(get_principal)`. At the HTTP adapter boundary, project `principal.user_id` into existing internal APIs (`SessionStore`, `AgenticRAG.ask`, `ToolContext`, confirmation callback, pending list/take). Do not read identity headers again in those handlers.
6. Do not use a global mutable variable or a `ContextVar` for authentication identity. Request-scoped dependency injection is explicit, concurrency-safe across FastAPI worker threads, and avoids leaking principals between requests. Propagating the full Principal through the entire agent core is deferred until authorization needs it; the core remains an application service, not an HTTP auth verifier.
7. Anonymous principal is not produced for protected routes. `/health` remains public and should not synthesize an anonymous identity.

## 7. Authentication Flow

### JWT mode

1. Router calls an API endpoint.
2. Auth dependency first runs `pre_auth_rate_limit(request)`, keyed by socket peer IP. XFF is ignored unless the immediate peer passes trusted-proxy allowlist validation.
3. FastAPI auth dependency reads configured `AUTH_MODE` (`jwt` by default).
4. Parse exactly one `Authorization: Bearer <token>` credential; reject missing header, wrong scheme, empty token and malformed compact JWT.
5. If `X-User-Id` is also present in jwt mode, reject the ambiguous legacy identity header with 400 before business logic. Missing/invalid Bearer remains 401 even when raw identity headers exist.
6. Call PyJWT with fixed `HS256` allowlist, server `AUTH_SECRET`, required `iss`/`aud`, and required claims `exp`/`iss`/`aud`/`sub`.
7. Verify signature, time claims, issuer, audience, then validate claim shapes and construct immutable Principal.
8. Route passes trusted `principal.user_id` to existing service calls. Role/permission decisions are reserved for M1-002; M1-001 does not invent roles.

### Development header mode

1. Operator explicitly sets `AUTH_MODE=dev_header` and `APP_ENV=development` or `test`.
2. Startup validation refuses this mode when `APP_ENV` is `production`/`prod` or is absent/unknown.
3. Dependency reads only a non-empty `X-User-Id`; it ignores role headers and returns `auth_method="dev_header"`.
4. This mode is not available as silent fallback after invalid JWT. Production Compose explicitly sets `APP_ENV=production`, `AUTH_MODE=jwt`.

### Error response

Use the existing structured HTTP error envelope: `{"error":{"code":"HTTP_401","message":"Authentication required or token invalid"}}`. Avoid distinguishing invalid signature vs unknown user in the public response. Keep internal logs free of raw token/signature/secret. A missing server auth config is logged as a config failure without printing the value; it is not represented as a successful anonymous request.

## 8. API Contract

| Endpoint | Required auth | Unauthenticated/invalid | Authorization |
|---|---|---|---|
| `GET /health` | Public | `200` as currently | No RBAC. Keep response free of secret/config values. |
| `POST /chat` | Bearer JWT in jwt mode; explicit dev header only in isolated `dev_header` | `401`; 400 if `X-User-Id` is also present in jwt mode | M1-001 authenticates; M1-002 defines role permissions. Existing session-owner check can still return 403; M1-003 owns robust store-level owner semantics. |
| `POST /chat/stream` | Same | `401` or 400 before starting SSE response | Auth/IP pre-limit happen before SSE headers/body. |
| `GET /pending` | Same | `401`; 400 for legacy identity header in jwt mode | Resolve owner from Principal; no client user id. Existing policy returns only current principal's pending actions. |
| `POST /confirm` | Same | `401` before evaluating action/write-tools state; 400 for legacy identity header in jwt mode | Resolve action owner from Principal. Existing wrong-owner/unknown action can remain `404`; role/action authorization policy is not expanded in this task. |

All four business endpoints require a token even for public RAG questions, per confirmed decision. Pydantic request validation may still return 422 for malformed bodies after framework validation; it must not allow request-supplied identity to override auth identity. API key does not replace Bearer authentication.

## 9. Dependency & Configuration

### Dependency

- **PROPOSED:** add `PyJWT>=2.8,<3` (verify exact supported version at implementation time) to `pyproject.toml` and `requirements.txt`. Since this repository's `api` extra is what enables FastAPI, it can be placed in the `api` extra and included by `requirements.txt`; ensure every documented HTTP install path includes it.
- Do not use `python-jose`, custom JWT code, or a test shim that masks missing PyJWT.
- Dependency installation is not part of this design review.

### Environment values

| Name | Proposed default | Required / validation | Notes |
|---|---|---|---|
| `AUTH_MODE` | `jwt` | Only `jwt` or `dev_header`; unknown values fail configuration. | No automatic mode switching. |
| `AUTH_SECRET` | unset | Required in jwt mode; >=32 UTF-8 bytes, non-placeholder, generated with >=256 bits entropy; startup fails closed if invalid. | HMAC signing and verification key. `repr=False` if put in `Settings`; length alone does not prove entropy. |
| `AUTH_ISSUER` | unset | Required; exact expected `iss`. | Must be specified by the approved issuer contract. |
| `AUTH_AUDIENCE` | unset | Required; expected API `aud`. | Must be specific to this API; do not accept arbitrary audience. |
| `APP_ENV` | unset / runtime-specific | For `dev_header`, must explicitly normalize to exactly `development` or `test`; absent/unknown/prod values reject the mode. Production Compose sets `production`. | Fail closed for unknown environments. |

`AUTH_SECRET`, `AUTH_ISSUER`, and `AUTH_AUDIENCE` must not have production-like placeholder defaults. Validate config before serving traffic. `AUTH_SECRET` is a symmetric key: issuer and all validators that possess it can sign valid tokens. Plan rotation (short token TTL and coordinated key change initially; `kid`/multi-key rotation requires separate explicit design).

### Docker Compose and local development

- Production Compose should set `APP_ENV=production`, `AUTH_MODE=jwt`, and require non-empty `AUTH_SECRET`, `AUTH_ISSUER`, `AUTH_AUDIENCE` by variable interpolation. Values come from an untracked deployment secret source or runtime secret manager; do not put real values in the checked-in example. This configuration alone does not make production ready: no real issuer exists yet.
- Update `.env.example` with safe non-secret placeholders/instructions only; never include a usable signing secret.
- Dev Compose should retain JWT as default. Developers/tests explicitly opt into `AUTH_MODE=dev_header` and `APP_ENV=development|test` only when intentionally using that isolated path.
- Do not automatically force dev-header mode in all tests. Main API integration tests should exercise real PyJWT verification with a test-only key; keep a separate dev-header behavior test.
- **DEC-004:** source review found no service-to-service use case. Remove `_check_key`/`X-API-Key` from browser/user HTTP auth and remove the production Compose `API_KEY` requirement. Do not put a shared API key in the frontend or use it as a limiter key. If a concrete service-to-service use case appears later, design a separate credential path then.

### Rate limiter and proxy trust

- Before JWT verification, key the existing pre-auth limiter by `request.client.host` (actual socket peer), not by any caller-supplied header.
- The current `TRUST_PROXY=1` branch accepts `X-Forwarded-For` without validating the immediate peer. M1-001 must stop trusting that header by default.
- If forwarding is required, use forwarded headers only when the immediate peer IP is within an explicit trusted proxy allowlist and the proxy sanitizes/sets the chain. `TRUST_PROXY=1` alone is insufficient. Without that verified setup, use socket peer IP.
- A post-auth bucket may use `Principal.user_id`; M1-001 only removes spoofable identity bucket sources. Limit values, distributed storage, full endpoint coverage remain M1-005.

## 10. File-by-File Implementation Plan

Before any implementation, recheck `git status` and inspect current diffs. The following files are already untracked/modified in this worktree; do not overwrite unrelated content. Scope all edits to M1-001 hunks.

| File | Category | Planned change | Reason / risk |
|---|---|---|---|
| `src/agentic_rag/auth.py` | **Must — new** | PyJWT verifier, immutable Principal, `get_principal` dependency, dev-header branch, safe auth errors and config validation | Central verified identity boundary; avoid custom crypto. |
| `src/agentic_rag/app.py` | **Must** | Protect four business endpoints with `Depends(get_principal)`; derive all user IDs from Principal; ignore `X-User-Id` in JWT mode; ensure auth runs before SSE starts | Main security boundary; API contract changes from raw header to Bearer token. |
| `src/agentic_rag/config.py` | **Must or May** | Add validated auth mode/issuer/audience and secret config, or provide equivalent typed auth settings; ensure secret is hidden from repr | Central config consistency; secret repr/log risk if not excluded. |
| `pyproject.toml`, `requirements.txt` | **Must** | Add PyJWT in API dependency set and normal app install manifest | Explicit user-selected dependency; installation path must include it. |
| `deploy/docker-compose.prod.yml` | **Must** | Require JWT config, explicitly set production environment and jwt mode; remove mandatory API_KEY | Missing auth env stops startup. Real-user readiness remains blocked until external trusted issuer is integrated. |
| `docker-compose.yml` | **Must / minimal** | Remove API_KEY pass-through for user auth; keep JWT default and do not enable dev_header implicitly | API key is not a user identity and no S2S use case was found. |
| `.env.example` | **Must** | Document auth variable names with unusable placeholders and generation instructions; remove API_KEY instructions unless a separate use case is later proven | No real/usable signing key in docs. |
| `frontend/index.html` | **Must for usable JWT UI** | Replace user-id/API-key fields with Bearer token entry and send Authorization; keep token only in in-memory page state and clear on unload; never use localStorage/sessionStorage/cookie persistence; show structured 401 guidance | This is token entry, not login. XSS, extensions and devtools can read active page state; HTTPS/CSP reduce but do not eliminate risk. |
| `tests/test_auth.py` | **Tests — new** | Unit tests for PyJWT verification/config/dev-header behavior | Isolate cryptographic and claim checks. |
| `tests/test_demo_and_api.py`, `tests/test_api_extras.py` | **Tests** | Replace raw-header API calls with valid test JWT; test endpoint policies and principal-derived identity | Existing assertions rely on insecure contract; preserve coverage for session/pending behavior. |
| `tests/js/console_smoke.js` | **Tests** | Assert Authorization Bearer header and absence of raw identity header for JWT mode | Frontend contract regression. |
| `src/agentic_rag/ratelimit.py` | **Must / minimal M1-001 integration** | Pre-auth uses socket peer IP; remove raw X-User-Id/X-API-Key key choices; do not trust XFF without peer proxy allowlist; optional Principal bucket only post-auth | Current code trusts raw headers and global TRUST_PROXY flag. Keep quota policy/storage/tuning for M1-005. |
| `README.md` | **Documentation** | Document auth modes, issuer prerequisites, JWT test/development flow and safe deployment config | Do after implementation; avoid implying login/SSO exists. |
| `docs/implementation/m1-001-auth-inspection.md` | **May** | Cross-reference verified differences/decision; only update if user permits implementation report updates | Existing untracked report should not be overwritten during this design-only task. |
| `docs/implementation/m1-001-auth-design.md` | **Out of edit scope** | Existing untracked design; preserve unchanged. This new document is the required deliverable. | Avoid overwriting handoff history and preserve pre-existing user work. |

Not in M1-001: `agent/memory.py` store-level owner redesign (M1-003), `cache.py` identity scope (M1-004), rate limiter algorithm/distributed backend (M1-005), roles/policy (M1-002), DB schema/migration, and `AgenticRAG`/ToolContext wholesale Principal refactor. If implementation inspection proves one is strictly required, stop and request a scope decision rather than silently expand.

## 11. Test Strategy

No tests were run or added in this design phase. Planned tests use PyJWT and test-only secrets. They must not use `.env`, production credentials or real identity provider calls.

### Auth unit/security regression cases

| Case | Expected behavior |
|---|---|
| Valid HS256 JWT with correct `sub`, `exp`, `iss`, `aud` | Principal contains exact trusted subject/issuer and `auth_method="jwt"`. |
| Missing Authorization | 401; `X-User-Id` alone does not authenticate. |
| Wrong scheme/empty Bearer/malformed compact token | 401; no parser or token details in response. |
| Invalid signature / different test secret | 401. |
| Expired `exp` | 401. |
| Wrong issuer | 401. |
| Wrong audience | 401. |
| Unsupported `alg` (`none`, HS384, RS256, algorithm confusion attempt) | 401; verifier allowlist remains exactly HS256. |
| Missing each required claim (`sub`, `exp`, `iss`, `aud`) | 401. |
| Invalid claim types: empty/non-string `sub`, malformed `aud`, invalid NumericDate | 401. |
| Future `nbf` or malformed time claims when present | 401. |
| Missing `AUTH_SECRET`/issuer/audience in jwt mode | Fail startup/config validation; never dev-header fallback. No secret value in logs. |
| Unknown `AUTH_MODE` | Fail closed. |
| `dev_header` + `APP_ENV=development` or `test` + nonempty user header | Principal with dev auth method; no roles granted. |
| `dev_header` with missing/blank user ID | 401. |
| `dev_header` with `APP_ENV=production`, `prod`, absent or unknown | Reject mode at configuration/startup. |
| JWT mode with only `X-User-Id` / `X-Roles` | 401. |
| Valid JWT `sub=SV001` plus any `X-User-Id` (matching or conflicting) | Reject with 400 before business logic; never choose an identity by precedence. Missing/invalid JWT plus raw identity header remains 401. |
| JWT has role claim but client role header conflicts | M1-001 does not grant authorization from either; role policy deferred to M1-002. |
| Secret config strength | Missing, blank, placeholder or <32 UTF-8-byte `AUTH_SECRET` fails startup in jwt mode; config error does not contain secret. Document that entropy must be generated, not inferred from length. |
| JWT failure logging | Invalid signature/expired/wrong issuer/audience/malformed token does not log or trace raw token, Authorization header, secret or exception text. Only safe error category may be recorded. |

### API/frontend integration cases

- `/health` returns 200 without token.
- Each of `/chat`, `/chat/stream`, `/pending`, `/confirm` returns 401 without/with invalid JWT, including when a raw user header is present.
- Each protected endpoint accepts valid test JWT; `/pending` and `/confirm` use the Principal subject, not request headers.
- Streaming authentication fails before response headers/SSE body start.
- `/chat` with a valid JWT and any extra `X-User-Id` fails 400 before service call; without a valid JWT it fails 401. Separate test confirms downstream `ToolContext`/pending owner get the subject from JWT when no legacy identity header is present.
- Test endpoint auth with write tools disabled confirms missing JWT still returns 401 per policy, rather than leaking endpoint feature state first.
- Frontend smoke test sends `Authorization: Bearer ...` in JWT mode, never `X-User-Id`/role headers; if it retains a dev-only header mode, mode must be server-selected and clearly isolated.
- Regression tests for existing 403 session-owner and 404 pending-action behavior stay distinct from 401 authentication behavior.
- Pre-auth rate-limit test confirms key uses socket peer IP and ignores raw X-User-Id/X-API-Key.
- `X-Forwarded-For` is ignored when TRUST_PROXY is false or immediate peer is not allowlisted; spoofing XFF cannot change key. When trusted proxy mode is enabled, test peer allowlist + sanitized chain selection.
- API key compatibility test confirms X-API-Key does not authenticate or change user/IP bucket; production config no longer requires it.
- Rate limiter test does not claim quota tuning/distributed semantics are completed; deeper policy remains M1-005.

Test status after future implementation must distinguish PASSED/FAILED/SKIPPED/NOT RUN. This design phase has all tests **NOT RUN**.

## 12. Security Considerations

- HS256 secret should be generated with at least 256 bits entropy, distributed through deployment secret management, never committed or logged, and not shared with browsers.
- Every service holding an HS256 secret can mint tokens. Do not give the signing secret to a frontend, test environment connected to production, or unrelated verifier. If that trust model is unacceptable, request approval to revisit asymmetric signing rather than silently expanding accepted algorithms.
- Enforce a minimum length/placeholder check and fail startup closed; minimum bytes cannot prove randomness/entropy. Operational key generation and custody remain mandatory.
- `iss` and `aud` are mandatory claims and expected values are mandatory server config in jwt mode. Do not accept issuer/audience supplied in request parameters or trust JWT header fields for policy.
- Only a trusted signer may issue `sub`. Raw headers/query/body remain untrusted. Do not add a convenience token endpoint accepting arbitrary user IDs.
- Do not log raw Authorization headers, full JWT claims, signing secrets, or decoder errors containing token text. Public 401 response should be generic.
- Keep access tokens short-lived. Revocation is not provided by a stateless HS256 verifier; key rotation invalidates all tokens signed with the old key unless explicit key-id/keyring support is designed later.
- CORS is not authentication. Production origins should remain explicitly configured; allowing a browser origin does not make a caller authenticated. Browser sends Bearer in Authorization header over HTTPS.
- Frontend manual token entry is suitable only for controlled integration after a trusted issuer exists. Keep it in memory only; do not persist in localStorage/sessionStorage or cookies. XSS, malicious extensions and devtools can read active page state; closing/reloading clears the token but does not protect an active compromised page. A proper IdP browser flow is not part of this task.
- `dev_header` is a deliberate insecure bypass. Gate it with explicit `APP_ENV`, fail in production, and avoid publishing it through public prod configuration.
- `X-Roles`, `X-Department`, body role fields and default `student` role must never affect Principal permissions.
- Subject mapping to student records is a deployment contract. Do not infer a student number from email/display name or allow the requester to choose it.
- Pre-auth rate limiting uses peer IP. Never trust XFF unless immediate peer is allowlisted as a trusted proxy and forwarded chain is sanitized; current boolean `TRUST_PROXY=1` alone is not sufficient. Post-auth principal bucket may be added, while quota tuning/distributed deployment remains M1-005.

## 13. Risks and Trade-offs

| Risk | Impact | Mitigation / decision needed |
|---|---|---|
| No issuer configured | JWT mode correctly rejects every caller; no production user can log in | Name trusted issuer and token contract before production rollout. Do not create issuer implicitly. |
| HS256 shared secret with external IdP | Verifier secret can also issue tokens; common OIDC IdPs may not support this deployment pattern | Confirm an issuer that supports HS256 securely or approve asymmetric algorithm change separately. |
| Issuer maps wrong `sub` to student ID | Principal may point to another student record if issuer mapping is incorrect | DEC-003 requires trusted issuer to map sub; validate mapping outside API and do not allow client selection. No issuer exists yet. |
| API contract break | Old scripts/UI/tests using X-User-Id receive 401 | Update tests/UI, document Bearer contract, provide isolated dev mode; no silent production compatibility fallback. |
| API_KEY overlap | Existing production Compose requires shared static key but source has no known S2S caller | DEC-004 removes requirement and user endpoint check; if a concrete S2S use case appears later, design separately. |
| Auth/rate-limit dependency order | Rate limiter currently runs using raw headers before endpoint handler | Pre-auth IP limiter runs before JWT; post-auth principal limit may be separate. Validate proxy peer before honoring XFF. |
| XFF proxy spoofing | `TRUST_PROXY=1` currently trusts forwarded header without checking peer | Default to socket peer; allow XFF only behind explicit trusted proxy address allowlist and sanitized chain. |
| Secret/config repr leakage | Typed settings or debug output may expose AUTH_SECRET | `repr=False`, avoid config dumps, redact logs, test no secret appears in errors. |
| `dev_header` accidentally deployed | Any caller can impersonate another user | Explicit `APP_ENV`, production startup rejection, Compose `AUTH_MODE=jwt`, regression test. |
| User IDs in logs/tools/cache | Verified identity does not automatically fix M1-003/M1-004 | Defer ownership/cache changes to their milestones; scope is visible in roadmap. |
| Tests rely on global app settings | Module-scope settings and TestClient fixtures may make env mutation order-sensitive | Inject auth config/dependency cleanly; tests use explicit monkeypatch/dependency overrides with teardown. |

## 14. Acceptance Criteria

| Criterion | Acceptance evidence |
|---|---|
| Repository scope preserved | Implementation diff limited to approved M1-001 hunks; no M1-002…M1-006 changes. |
| PyJWT use | Production verifier imports and uses PyJWT; no custom JWT parsing/crypto; dependency manifests cover HTTP installs. |
| Safe JWT verification | PyJWT only; HS256 allowlist; signature, expiration, issuer, audience verified; `exp`/`iss`/`aud`/`sub` required; strict types and non-empty `sub`; malformed/unsupported tokens receive generic 401. |
| Principal trusted | Frozen minimal Principal built only after verification or explicitly allowed dev mode; no default role/permission; identity never comes from raw client header. |
| Endpoint policy | `/health` public; four business endpoints JWT required; no anonymous fallback; authentication happens before SSE stream begins. |
| Development mode isolation | `AUTH_MODE=jwt` default; `dev_header` requires `APP_ENV=development` or `test`; production, absent or unknown APP_ENV rejects it at startup. No role from header. |
| Authorization boundary | M1-001 performs authentication only; no default student role or new RBAC policy; 403 semantics remain reserved for existing owner checks/M1-002 policy. |
| Downstream identity | Session, agent/tool context, confirmation and pending actions receive trusted Principal subject; `sub` is issuer-mapped to student account ID; spoofed raw identity is rejected/never used. |
| Frontend and tests | API tests use valid JWT or isolated dev mode; UI sends Bearer token; JS smoke tests no longer assert raw user header for jwt mode. |
| Deployment config | Production Compose requires mode/secret/issuer/audience, sets production mode, removes unused API_KEY requirement and cannot start in dev_header; example contains no usable secret. Production real-user readiness remains explicitly false until a trusted issuer is selected/integrated. |
| Secret/log hygiene | Missing/weak/placeholder AUTH_SECRET fails startup without secret disclosure; JWT failures log safe categories only and never token/Authorization header/exception text. |
| Rate-limit source | Before auth uses socket peer IP; raw X-User-Id/X-API-Key never key identity bucket; XFF is ignored absent verified trusted proxy peer. |
| Credential ambiguity | JWT plus X-User-Id is rejected before business code; no fallback or header precedence path exists. |
| No secret disclosure | No actual token or secret values in logs, API errors, docs or committed env; variable names and non-usable placeholders are allowed. |
| Regression result | Auth cases and relevant existing suite run with real PyJWT dependency; actual pass/fail/skip/not-run recorded. No claim of test pass before execution. |

## 15. Remaining Operational Prerequisites

The architecture decisions above are approved and do not require re-approval. These operational inputs remain prerequisites for production real-user readiness:

1. Select/provision a trusted HS256 issuer outside this API; confirm it can issue `exp`, `iss`, `aud`, `sub`, uses the approved audience/issuer, and maps `sub` to student account ID. Do not provide the signing secret in this document or chat.
2. Establish secure secret generation, custody, deployment injection and rotation with the issuer. If no issuer can safely support HS256, stop production integration and request a separate cryptographic architecture decision; do not silently enable another algorithm.
3. Configure trusted proxy addresses and confirm the proxy sanitizes forwarded headers before enabling XFF support. Until then use socket peer IP.
4. Remove the unused API_KEY setting from user auth/deployment config unless a specific service-to-service consumer is demonstrated and separately scoped.

**Design status:** architecture updated per DEC-001…DEC-007. No login or issuance endpoint is designed. Production remains **NOT READY** for real users while no trusted issuer exists. This document is ready for implementation review; implementation has not started and no M1-002…M1-005 work is included.
