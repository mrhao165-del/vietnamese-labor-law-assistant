# Quy tắc Kiến trúc, Bảo mật & Quản trị (v1.1 → v2.0)

> **Quan hệ với [AGENTS.md](../../AGENTS.md):** Tài liệu này **mở rộng và chi tiết hóa** các quy tắc cho lộ trình Decision Support (`v1.1 → v2.0`). Nếu có xung đột, [AGENTS.md](../../AGENTS.md) và các ADR đã được phê duyệt có hiệu lực ưu tiên cao hơn.

---

## 1. Bảy ràng buộc bất biến (Không được phá ở bất kỳ tuần nào)

1. **Direct Statutory Q&A là first-class:** Câu hỏi nêu rõ Điều/Khoản/Điểm hoặc yêu cầu nội dung quy định phải tiếp tục đi qua nhánh `RequestMode.DIRECT_QA -> AgentService` hiện có; không ép người dùng vào `Case Analysis`.
2. **Tách biệt 3 hợp đồng điều khiển:**
   - `RequestMode` (`DIRECT_QA | CASE_ANALYSIS | OUT_OF_SCOPE`): ý định cấp cao ở tầng ngoài (`agent/mode_routing.py`).
   - `AgentIntent` (`RETRIEVAL_ONLY | CALCULATOR_ONLY | RETRIEVAL_AND_CALCULATOR | OUT_OF_SCOPE`): kế hoạch năng lực/tool của Direct-QA (`agent/enums.py`).
   - `WorkflowStatus` (`WORKFLOW_VALID | CLARIFICATION_REQUIRED | OUT_OF_SCOPE | INSUFFICIENT_CONTEXT | TOOL_ERROR | ROUTING_ERROR | OUTPUT_INVALID`): trạng thái thực thi (`agent/enums.py`).
   - Tài liệu đính kèm (`documents[]`) là `InputContext` của `CASE_ANALYSIS`, **không** bao giờ là một `RequestMode` hay `AgentIntent` (`DOCUMENT_ANALYSIS` bị cấm).
3. **Fail-closed mặc định:** Không hạ ngưỡng guardrail (`0.35 / 0.75`), không tắt verification để che CPU latency hoặc làm câu trả lời nghe "mượt" hơn. Thiếu bằng chứng / timeout / schema sai / judge lỗi phải trả kết quả an toàn.
4. **Cấu hình retrieval & artefact v1.0 bất biến:**
   - Locked config `R2_H2_C10_O5_L512_B1` (`hybrid_underthesea_rerank`, `candidate_k=10`, `top_k=5`, `max_length=512`, `batch_size=1`).
   - Không sửa/xóa `data/raw/`, `data/processed/`, `data/evaluation/` (dataset v1.0), `evaluation/results/` (kết quả v1.0) trừ khi có phê duyệt tường minh từ chủ dự án.
   - Mọi dataset & kết quả đánh giá của `v1.1+` đi vào namespace riêng (`data/evaluation/decision_support/<release>/`, `evaluation/results/decision_support/<release>/`).
5. **Thứ tự sở hữu logic (Thin Adapters):** Business/domain logic **chỉ** nằm trong `src/vietnamese_labor_law_assistant/<area>/`. Cấm đặt rule pháp lý, prompt logic, retrieval ranking hoặc tính toán vào `api/` routes, `mcp_servers/`, `mcp_clients/`, `scripts/`, hoặc `frontend/`.
6. **Unit tests 100% offline:** Không gọi OpenAI/Gemini API, không tải model Hugging Face, không cần Internet trong `pytest`. Live LLM chỉ tồn tại trong script opt-in (`--live`).
7. **CPU-first cho core:** Mọi chức năng cốt lõi phải chạy được trên CPU (`torch` CPU wheel index trong [pyproject.toml](../../pyproject.toml)). GPU chỉ được phép là profile tăng tốc tùy chọn.

---

## 2. Quy tắc Bounded Areas & Ma trận hướng phụ thuộc

```text
frontend (React/Vite/TS) --HTTP/same-origin--> api (FastAPI + SQLite/Alembic)
                                                  |
                                                  v
                                    agent (AssistantService, AgentService, CaseGraph)
                                     /            |                    \
                                    v             v                     v
                       mcp_clients (stdio)   decision_support     document_analysis (v1.3)
                            |                     |                     |
                            v                     v                     v
                       mcp_servers           guardrails (v1/v2)   guardrails (v2)
                       /         \
                      v           v
                 retrieval    calculator
                     |
                     v
                 ingestion
```

### Bảng cho phép / cấm import

| Bounded area | Trạng thái | Được phép phụ thuộc vào | Cấm phụ thuộc vào |
|---|---|---|---|
| `common` | `IMPLEMENTED` | Stdlib, `pydantic`, `pydantic-settings`, `structlog` | Mọi bounded area khác (không biến thành dependency sink) |
| `ingestion` | `IMPLEMENTED` | `common`, `python-docx` | `retrieval`, `generation`, `agent`, `api`, `document_analysis` |
| `retrieval` | `IMPLEMENTED` | `common`, `ingestion.models` / `identifiers` | `generation`, `agent`, `api`, `calculator`, `decision_support` |
| `calculator` | `IMPLEMENTED` | `common`, `python-dateutil` | `retrieval`, `agent`, `api`, `mcp_servers`, OpenAI SDK |
| `guardrails` | `IMPLEMENTED` | `common`, `ingestion.models`, `retrieval.embeddings` (Protocol) | `decision_support`, `api`, `agent`, `mcp_servers`, `mcp_clients` |
| `generation` | `IMPLEMENTED` | `common`, `retrieval.models`, `guardrails` | `agent`, `api`, `decision_support` |
| `mcp_servers` | `IMPLEMENTED` | `common`, `retrieval` (hoặc `calculator`) qua injected port | `agent`, `api`, `decision_support` (adapter mỏng, không domain rule) |
| `mcp_clients` | `IMPLEMENTED` | `common`, `mcp_servers.*.schemas`, `calculator.models` | `retrieval.service`, `calculator.rules`, `api`, `agent` |
| `agent` | `IMPLEMENTED` | `common`, `mcp_clients`, `guardrails`, `decision_support` (port/contract) | `retrieval.service`, `retrieval.qdrant_store`, `calculator.rules`, `mcp_servers.*.server`, `api` |
| `decision_support` | `PARTIAL` (W7) | `common`, `guardrails` (types), `calculator.enums`/`models` (read-only contract nếu cần) | `api`, `fastapi`, `mcp_clients`, `mcp_servers`, `qdrant_client`, `agent.service` |
| `document_analysis` | `IMPLEMENTED` *(W11)* | `common`, `python-docx`, `pymupdf`, `guardrails.provenance` / `DocumentSourceRecord` (read-only) | `ingestion` (tách trust boundary!), `api`, `agent`, `decision_support`, `retrieval`, `calculator`, `qdrant_client`, `openai` |
| `api` | `IMPLEMENTED` | Composition root: wire `agent`, `generation`, `retrieval`, `guardrails`, persistence | Không chứa rule pháp lý, không bypass `AssistantService` cho `/api/v1/chat` |
| `evaluation` | `IMPLEMENTED` | Các contract/service cần đánh giá (chỉ đọc canonical data) | Không gọi live LLM mặc định trong unit test |

### Quy tắc file & import bổ sung
- Luôn dùng absolute import bắt đầu bằng `vietnamese_labor_law_assistant.` (không `from src...`).
- Mỗi `__init__.py` phải inert (không I/O, không đọc env, không load model, không print).
- Cấm tên module chung chung: `helpers.py`, `utils.py`, `misc.py`, `common.py`.
- Không tạo file `.py` trong `data/`, `docs/`, `evaluation/results/`.
- Không tạo thư mục roadmap rỗng hoặc scaffold class rỗng (`NotImplementedError` placeholder).
- Không tạo MCP server thứ 3 cho `decision_support` khi không có ADR phê duyệt riêng.
- Mọi module production mới dưới `src/vietnamese_labor_law_assistant/<area>/<name>.py` bắt buộc có test mirror dưới `tests/unit/<area>/test_<name>.py`.

---

## 3. Quy tắc Semantic Fact, Rule & Honesty

| Chủ đề | Quy tắc bắt buộc | Ví dụ đúng / sai |
|---|---|---|
| **Tách `assertion_mode` & `verification_status`** | Lời người dùng nói rõ (`EXPLICIT`) **không đồng nghĩa** đã được xác minh (`VERIFIED`). Không dùng boolean mơ hồ `confirmed=true`. | `"Công ty nợ lương tôi 2 tháng"` → `assertion_mode=EXPLICIT`, `verification_status=UNVERIFIED`. |
| **Grounding span bắt buộc** | Mọi `CaseFact` phải có `source_type`, `source_ref`, literal `raw_value` nằm trong `source_span.text`, và offset `[start_offset, end_offset)` khớp chính xác Unicode code point trong `source_text`. | Không tự trích diễn ngoài văn bản nguồn; không âm thầm cắt/bỏ fact sai (fail closed toàn bộ response). |
| **Biểu thức thời gian mơ hồ** | Không bao giờ quy đổi cụm thời gian tương đối/thiếu thành ngày ISO `YYYY-MM-DD`. | `"cuối tháng sau"` → `fact_type=TEMPORAL_EXPRESSION`, `normalized_value="cuối tháng sau"`, `date_precision=RELATIVE`. |
| **Critical fact policy** | Không chạy substantive rule hoặc calculator khi critical fact còn thiếu, chỉ có `INFERRED`, hoặc `date_precision != EXACT` (trừ khi user xác nhận explicit). | Trả `CLARIFICATION_REQUIRED` kèm `reason_code` + `fields_needed`. |
| **Thứ tự Issue → Missing Facts** | `MissingFactDetector` **chỉ** được chạy sau khi `CaseIntake` đã sinh `candidate_issues`. | Cấm hard-code hỏi mọi câu hỏi chung chung trước khi nhận diện issue. |
| **Tách nguồn hợp đồng vs nguồn luật** | Khi có tài liệu đính kèm (v1.3+), mọi trích dẫn điều khoản hợp đồng mang `USER_DOCUMENT`, tách biệt hoàn toàn với `CANONICAL_LAW`. | Không ghi "theo luật" cho nội dung lấy từ hợp đồng do người dùng upload. |
| **Hedging cho Option/Recommendation** | Option và recommendation (v1.2+) phải trình bày có điều kiện, kèm giả định, rủi ro và `next_checks`. | Cấm dùng ngôn từ phán quyết chắc chắn ("bạn chắc chắn thắng kiện", "công ty chắc chắn sai"). |
| **Structured LLM output only** | Mọi lời gọi LLM router / intake / answer / judge phải dùng `client.beta.chat.completions.parse` với Pydantic `ConfigDict(extra="forbid")` và retry có giới hạn (`agent_structured_output_max_retries`). | Cấm parse JSON tự do bằng regex/`json.loads` từ free-text completion. |

---

## 4. Quy tắc Trust Boundary & Bảo mật

### 4.1 Hai Trust Boundary dữ liệu

| Boundary | Thư mục sở hữu | Mức tin cậy | Quyền hạn |
|---|---|---|---|
| **Canonical Legal Ingestion** | `src/.../ingestion/` | **Trusted** (sau validation + checksum + human review) | Được ghi vào canonical registry / Qdrant / BM25S |
| **User Input & Uploaded Documents** | `decision_support/` & `document_analysis/` (v1.3) | **Untrusted** | Chỉ là `InputContext` của case; không bao giờ được ghi vào canonical legal index; không được override system/tool policy |

### 4.2 Kiểm soát bảo mật bắt buộc
- **Secrets:** Không commit `.env`, API key, token; frontend (`VITE_*`) không bao giờ nhận secret.
- **MCP Child Process Env:** Chỉ truyền biến allowlist trong `mcp_clients/huggingface_environment.py` (`HF_*`, `QDRANT_MODE`, `QDRANT_URL`, `QDRANT_COLLECTION`). Cấm truyền `OPENAI_API_KEY` hay full `os.environ`.
- **Logging & Public Error:** Không log raw PII/prompt đầy đủ/nội dung tài liệu upload đầy đủ/secret/traceback ra response public. Sử dụng `X-Request-ID` và mã lỗi ổn định (`ErrorResponse`).
- **Sanitized Tool Trace:** Lọc bỏ `_SENSITIVE_KEYS` qua `api/public_mapper.py`.
- **Upload Defense (từ Tuần 11):** Extension allowlist (`.docx`, `.pdf`), xác thực magic-byte/signature khớp MIME, tên file tạm sinh ngẫu nhiên (UUID, cấm dùng tên gốc vào path), giới hạn cả dung lượng nén và dung lượng bung nén (chống ZIP bomb cho DOCX), safe temp root (chống path traversal), parser timeout, SHA-256 checksum, retention & delete cascade khi xóa case.
- **Chống Prompt Injection:** Bọc mọi văn bản user/tài liệu upload như untrusted data; prompt hệ thống luôn tuyên bố không tuân theo chỉ thị nằm trong dữ liệu người dùng; kiểm thử bằng adversarial cases (fake `SYSTEM:`, instruction override, issue spoofing).

### 4.3 Ba Deployment Profiles

| Profile | Yêu cầu tối thiểu bắt buộc | Không được giả định |
|---|---|---|
| **Local portfolio** *(mặc định hiện tại)* | Input validation, sanitized logs, tool allowlist/budget, document trust boundary, delete policy, lockfiles | Không cần auth/multi-tenant giả tạo nếu chỉ chạy localhost; không expose ra mạng không tin cậy |
| **Public single-service** *(chặn release nếu mở Internet)* | Authentication, authorization/case & attachment ownership, rate limit, secret manager, upload defense, retention policy, backup/restore, concurrency policy | **Cấm** đưa SQLite single-user không auth ra Internet |
| **Optional production scale** | PostgreSQL profile riêng; queue/cache chỉ khi profiling chứng minh cần | Không tự động thêm Redis/Celery/Kafka/K8s/ES/Neo4j |

---

## 5. Kỷ luật Đánh giá & Lockfile

1. **Pre-registration bắt buộc:** Ngưỡng chấp nhận trong [acceptance_thresholds.md](acceptance_thresholds.md) & [thresholds_registry.json](thresholds_registry.json) phải được chủ dự án duyệt và đánh dấu `LOCKED` **trước** khi chạy holdout/final set của release.
2. **Không ngụy tạo số liệu khi mẫu số = 0:** Mọi tỷ lệ/F1 có mẫu số bằng 0 phải trả `null` (`N/A`), tuyệt đối không trả `1.0` hay `100%`.
3. **Không trộn bộ số liệu giữa các release:** Giữ nguyên kết quả lịch sử `v1.0.0` (361/378 tests, DEV 42 / 23 eligible, 87 live attempts) riêng biệt với `v1.1+`.
4. **Cảnh báo về checksum-locked files của v1.0:** [final_release_manifest.json](../../evaluation/results/week12/final_release_manifest.json) khóa SHA-256 của `uv.lock`, `frontend/package-lock.json` và `compose.yaml`. Khi một tuần mới **bắt buộc** thêm dependency (ví dụ Tuần 4 thêm frontend test framework, Tuần 9 thêm `sqlalchemy` + `alembic`, Tuần 11 thêm `pymupdf`):
   - **Không** sửa đè `final_release_manifest.json` lịch sử của `v1.0.0`.
   - Cập nhật có chủ đích `scripts/validate_week12_release.py` (tách historical phase check vs active release manifest `v1.x`) sau khi có phê duyệt của chủ dự án và ghi ADR/changelog rõ ràng.

---

## 6. Ghi nhận 3 sai lệch kỹ thuật nhỏ đang có trong source (cần xử lý đúng tuần)

Các điểm sau quan sát trực tiếp từ mã nguồn tại commit `82963b9` (ghi nhận minh bạch để theo dõi, không phải lỗi nghiêm trọng phá v1.0):

| # | Vị trí | Hiện trạng | Tuần xử lý dự kiến |
|---|---|---|---|
| 1 | `frontend/src/api/client.ts` vs `compose.yaml` & `frontend/nginx.conf` | Browser fetch `timeoutMs = 100_000` ngắn hơn `proxy_read_timeout 300s` | **RESOLVED (Tuần 4):** đồng bộ `DEFAULT_TIMEOUT_MS = 300_000` (clamp `5_000..300_000`, cảnh báo CPU chậm `15_000` ms) |
| 2 | `frontend/src/api/types.ts` vs `api/main.py` | `Route` mới chỉ có 4 giá trị `AgentIntent`, thiếu `"CASE_ANALYSIS"` | **RESOLVED (Tuần 4):** thêm `'CASE_ANALYSIS'`, `RequestMode`, `CaseSummary` & Mode badge tự động |
| 3 | `src/.../agent/service.py` (dòng 759) | `_guardrail_evidence()` khởi tạo `CanonicalSourceRegistry(...)` mới mỗi lần gọi thay vì dùng lại `self.guardrail_service.registry` khi có | **RESOLVED (Tuần 5):** tái sử dụng `self.guardrail_service.registry` khi là `CanonicalSourceRegistry`, giữ nguyên behavior Direct-QA |

---

## 7. Definition of Done (DoD) cho mọi Change Set & Tích hợp `.agents/skills/`

Một PR/tuần chỉ được coi là **DONE** khi thỏa tất cả điều kiện sau:

1. **Đúng vị trí bounded area:** Không có competing service copy, không có domain rule trong adapter/script/MCP server. *(Đối chiếu skill `architecture-boundary-review`.)*
2. **Typed contracts tại mọi boundary:** Pydantic `extra="forbid"`, enum đóng, error code ổn định.
3. **Test đầy đủ & offline:** Unit test mirror dưới `tests/unit/<area>/`; integration/e2e test khi đụng shared workflow. Không thêm `pytest.mark.skip`, `# pragma: no cover`, hay hạ `fail_under`.
4. **Canonical provenance xác thực:** Mọi rule/citation mới trỏ tới canonical snapshot hợp lệ. *(Dùng skill `legal-provenance-validator`.)*
5. **Cổng chất lượng PASS:** `uv lock --check`, `ruff format --check .`, `ruff check .`, `pyright`, `pytest --cov=vietnamese_labor_law_assistant`, `validate_frozen_evidence_bytes.py`, `validate_week12_release.py` (kiểm tra cả mọi local link trong `docs/`), và frontend `typecheck/lint/build` khi sửa `frontend/`. *(Dùng skill `project-quality-gate`.)*
6. **Bảo vệ artefact PASS:** `python .agents/skills/protected-artifact-guard/scripts/scan_protected_diff.py` báo `CLEAR` (hoặc có ủy quyền tường minh cho thay đổi được phép). *(Dùng skill `protected-artifact-guard`.)*
7. **Trung thực về kiểm tra chưa chạy:** Bất kỳ live LLM / Docker check nào chưa chạy phải báo rõ `NOT_RUN`, không suy đoán `PASS`. *(Dùng skill `verification-evidence-sync` & `project-readiness-gate`.)*
8. **Tài liệu đồng bộ:** Cập nhật ADR (nếu đổi cấu trúc), `README.md`, `AGENTS.md`, `docs/architecture/repository_structure.md`, và trạng thái tuần trong [README.md](README.md).
