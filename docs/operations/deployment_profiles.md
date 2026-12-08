# Runbook: Deployment Profiles (`local` vs `public` vs `scale`)

> Tham chiếu chuẩn mực quản trị tại [rules_and_governance.md](../decision_support/rules_and_governance.md) §4.3 và [spec_phase_d_v2_0_temporal_corpus_and_hardening.md](../decision_support/spec_phase_d_v2_0_temporal_corpus_and_hardening.md) §3.3. Mẫu biến môi trường xem tại [.env.example](../../.env.example).

---

## 1. Ma trận so sánh 3 Deployment Profiles

| Tiêu chí | `local` *(mặc định portfolio)* | `public` single-service *(expose Internet)* | `scale` *(tùy chọn khi cần đa worker)* |
|---|---|---|---|
| **Biến `DEPLOYMENT_PROFILE`** | `local` | `public` | `public` + profile DB riêng |
| **Xác thực HTTP `/api/v1/*`** | Tùy chọn (mặc định dùng không JWT trên localhost; bỏ qua `Authorization` nếu không bật `PUBLIC_JWT_SIGNING_KEY` / alias `PUBLIC_AUTH_SECRET`) | **Bắt buộc** `PUBLIC_JWT_SIGNING_KEY` (alias `PUBLIC_AUTH_SECRET`, `>= 32` ký tự) -> Bearer JWT HS256 (`exp`, `nbf`, `iss`, `aud`, `sub`); thiếu/sai/hết hạn/`alg=none` trả `401 UNAUTHENTICATED` | IdP / OIDC hoặc JWT tập trung phía gateway + cùng rule kiểm tra `sub` |
| **Cô lập sở hữu (`owner_id`)** | Bảo vệ cross-owner khi cả row & caller đều có `owner_id` khác nhau; tương thích lịch sử ẩn danh `local` | **Cứng trên toàn bộ 10 bảng:** `conversations`, `messages`, `feedback`, `cases`, `case_fact_revisions`, `case_events`, `case_documents`; **bỏ qua** `X-Owner-ID` giả mạo khi JWT đang bật; liên kết chéo user trả `403` | Giữ nguyên isolation theo `sub` + RBAC ở lớp truy cập |
| **Upload tài liệu (`case_documents`)** | Bật với 12 lớp kiểm soát ở `local` | **Fail-closed `403 PUBLIC_UPLOAD_DISABLED`** trừ khi thỏa đồng thời: `PUBLIC_JWT_SIGNING_KEY != None` (hoặc alias `PUBLIC_AUTH_SECRET`), `PUBLIC_RATE_LIMIT_ENABLED=true`, và `DOCUMENT_PUBLIC_UPLOAD_ENABLED=true` | Cùng rule upload defense + object storage tách biệt ngoài container API |
| **Rate Limit & Concurrency** | `ConcurrencyGuard` bảo vệ heavy path khỏi OOM (`503 SERVER_OVERLOADED`) | **Bắt buộc** `PUBLIC_RATE_LIMIT_ENABLED=true` (bucket riêng `chat`, `upload`, `general` -> `429 RATE_LIMIT_EXCEEDED` + `Retry-After`) + `ConcurrencyGuard` (`503`) | Reverse proxy / API gateway rate limit + backend semaphore đồng bộ |
| **Database & Concurrency Policy** | SQLite `WAL` + `synchronous=NORMAL` + `busy_timeout=5000` + `foreign_keys=ON` | SQLite `WAL` + **`uvicorn --workers 1`** (single-service) để tránh xung đột write-lock đa tiến trình | PostgreSQL riêng khi profiling chứng minh single-worker không đáp ứng tải |
| **Quản lý Secret** | `.env` cục bộ (bị `.gitignore` chặn commit) | Tiêm biến môi trường từ Secret Manager của host/Docker secret; **không** đưa `OPENAI_API_KEY` hay `PUBLIC_JWT_SIGNING_KEY` / `PUBLIC_AUTH_SECRET` vào git hoặc `VITE_*` | External Vault / Cloud KMS |
| **Cấm mặc định** | Không tự tắt guardrail/verification | **Cấm** chạy `DEPLOYMENT_PROFILE=public` thiếu `PUBLIC_JWT_SIGNING_KEY` (nên `/ready` trả `503 public_auth_configured: false`) | **Cấm** thêm Redis / Celery / Kafka / K8s / Elasticsearch / Neo4j khi chưa có số liệu profiling chứng minh nút thắt |

---

## 2. Checklist kiểm tra trước khi chuyển sang `public`

1. Thiết lập `DEPLOYMENT_PROFILE=public`.
2. Sinh và nạp `PUBLIC_JWT_SIGNING_KEY` (hoặc alias tương thích `PUBLIC_AUTH_SECRET`) ngẫu nhiên độ dài `>= 32` ký tự qua secret manager; kiểm tra `PUBLIC_AUTH_ISSUER` và `PUBLIC_AUTH_AUDIENCE` khớp identity provider cấp token.
3. Bật `PUBLIC_RATE_LIMIT_ENABLED=true` với ngưỡng phù hợp CPU (mặc định: `20/phút` cho chat/query, `10/phút` cho upload, `120/phút` cho general; `API_MAX_CONCURRENT_HEAVY_REQUESTS=4`).
4. Chỉ đặt `DOCUMENT_PUBLIC_UPLOAD_ENABLED=true` nếu thực sự cho phép user Internet upload DOCX/PDF; ngược lại giữ `false` để fail-closed `403`.
5. Thu hẹp `CORS_ALLOWED_ORIGINS` về đúng domain HTTPS công khai (không `*`), chạy `uvicorn` với **1 worker** cho SQLite `WAL`, và bật reverse-proxy HTTPS + `client_max_body_size 11m` đồng bộ với `DOCUMENT_MAX_COMPRESSED_BYTES`.
6. Xác minh `/ready` trả `200` (`public_auth_configured: true`) và chạy [verify_v2_0_week15_hardening.py](../../scripts/verify_v2_0_week15_hardening.py) trước khi mở traffic.

---

## 3. Quan sát Telemetry & Cảnh báo vận hành

- API phát sự kiện `assistant_request_telemetry` đã làm sạch toàn bộ khóa nhạy cảm (`authorization`, `api_key`, `secret`, `token`, `raw_text`, `document_text`, `prompt`) qua [logging.py](../../src/vietnamese_labor_law_assistant/common/logging.py) và [telemetry.py](../../src/vietnamese_labor_law_assistant/common/telemetry.py).
- Tổng hợp báo cáo `p50`/`p95` latency, tỷ lệ clarification, phân bố MCP tool và kiểm tra `pii_leak_detected == 0` trực tiếp từ JSON logs:
  ```powershell
  .\.venv\Scripts\python.exe scripts\summarize_telemetry_logs.py --input path\to\api.jsonl
  ```
- Khai thác CPU tải chuẩn hóa theo [load_test_cpu_v2.py](../../scripts/load_test_cpu_v2.py) trước mọi quyết định scale sang PostgreSQL hoặc worker queue.
