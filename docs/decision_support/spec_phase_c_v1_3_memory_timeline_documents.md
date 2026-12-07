# Đặc tả Kỹ thuật Giai đoạn C (`v1.3` — Tuần 9–12): Migrations, Case Memory, Legal Timeline & Secure Document Analysis

> **Trạng thái:** Tuần 9 (`IMPLEMENTED` *offline* — **5/5** cổng `LOCKED` `PASS` trên `16/16` kịch bản, ADR [adr_persistence_case_memory.md](../architecture/adr_persistence_case_memory.md), lockfile manifest [v1_3_lockfile_manifest.json](../releases/v1_3_lockfile_manifest.json)); Tuần 10 (`IMPLEMENTED` *offline* — **4/4** cổng `LOCKED` `PASS` trên `24/24` kịch bản, gồm `timeline.py`, calculator gate, append-only `case_events`, `GET /api/v1/cases/{id}/timeline`, và `LegalTimelineSection.tsx`); Tuần 11 (`IMPLEMENTED` *offline* — **6/6** cổng `LOCKED` `PASS` trên `30/30` kịch bản, ADR [adr_document_analysis_boundary.md](../architecture/adr_document_analysis_boundary.md), `document_analysis/`, `api/document_routes.py`, `LocalAttachmentCleanupHook`, và `pymupdf`+`python-multipart` trong lockfile manifest); Tuần 12 (`IMPLEMENTED` *offline* — **2/2** cổng `LOCKED` `PASS` trên `32/32` ca, tổng **17/17** `v1_3` cổng offline PASS trên `102/102` ca nháp tại [v1_3_release_notes.md](../releases/v1_3_release_notes.md); chờ independent human review trước freeze holdout).
> **Mục tiêu phát hành `v1.3`:** Đưa trạng thái vụ việc thành **Structured Case Memory** có lịch sử migration (SQLAlchemy 2.0 Core + Alembic), xây dựng **Legal Timeline** nhận thức độ chính xác ngày, và bổ sung **Secure Document Analysis** (`document_analysis/`) với trust boundary riêng cho file người dùng upload.

---

## 1. Tuần 9: Migration Foundation + Structured Case Memory

### 1.1 Nâng cấp Persistence: SQLAlchemy 2.0 Core + Alembic
- **Cơ sở dữ liệu mặc định vẫn là SQLite** (`APP_DB_PATH`). PostgreSQL chỉ là profile tùy chọn ở quy mô production scale (không bắt buộc để clone-to-run).
- Chọn **SQLAlchemy 2.0 Core** (schema-centric, tường minh, nhẹ, dễ kiểm soát SQL) + **Alembic** với `render_as_batch=True` để hỗ trợ `ALTER TABLE` an toàn trên SQLite.
- *(Ghi chú dependency/lockfile: Thêm `sqlalchemy` và `alembic` vào `pyproject.toml`/`uv.lock` — áp dụng quy tắc Mục 5.4 của [rules_and_governance.md](rules_and_governance.md), giữ nguyên `final_release_manifest.json` lịch sử của v1.0.)*
- **Chuỗi migration bắt buộc:**
  - `0001_baseline_v1_0_conversations.py`: Đồng bộ schema hiện hữu (`conversations`, `messages`, `feedback`, index `idx_messages_conversation_created`). Phải hỗ trợ **stamp/upgrade an toàn trên DB v1.0 đã tồn tại** (không lỗi `table already exists`, không mất dữ liệu).
  - `0002_case_memory_tables.py`: Thêm các bảng Case Memory bên dưới với `PRAGMA foreign_keys = ON` và `ON DELETE CASCADE`.

### 1.2 Sơ đồ thực thể (ERD) Case Memory

```mermaid
erDiagram
    conversations ||--o{ messages : contains
    messages ||--o| feedback : receives
    cases ||--o{ case_conversations : links
    conversations ||--o{ case_conversations : links
    cases ||--o{ case_fact_revisions : records
    cases ||--o{ case_issue_snapshots : tracks
    cases ||--o{ case_events : orders
    cases ||--o{ case_documents : owns
    cases ||--o{ case_analysis_runs : logs

    cases {
        string id PK
        string owner_id "nullable in local profile"
        string title
        string status "OPEN | CLARIFYING | ANALYZED | ARCHIVED"
        string created_at
        string updated_at
    }
    case_fact_revisions {
        string revision_id PK
        string case_id FK
        string fact_id
        int revision_number
        string fact_key
        string fact_type
        string raw_value
        string normalized_value_json
        string assertion_mode "EXPLICIT | INFERRED"
        string verification_status "UNVERIFIED | CORROBORATED | DISPUTED"
        string source_type "USER_MESSAGE | USER_DOCUMENT"
        string source_ref
        string source_span_json
        string supersedes_revision_id "nullable"
        string conflict_group_id "nullable"
        string created_at
    }
    case_issue_snapshots {
        string id PK
        string case_id FK
        string run_id FK
        string issue_code
        string status "CANDIDATE | ACTIVE | POSSIBLE | RESOLVED_OUT | UNSUPPORTED_SCOPE"
        string payload_json
        string created_at
    }
    case_events {
        string id PK
        string case_id FK
        string event_type
        string date_value "raw or ISO when EXACT"
        string date_precision "EXACT | MONTH | YEAR | RELATIVE | UNKNOWN"
        string source_ref
        string assertion_mode
        string verification_status
        string conflict_group_id "nullable"
        string created_at
    }
    case_documents {
        string id PK
        string case_id FK
        string owner_id "nullable in local profile"
        string stored_filename "UUID-generated only"
        string display_name_sanitized
        string media_type
        int compressed_size_bytes
        int expanded_size_bytes
        string sha256
        string extraction_quality
        string retention_expires_at "nullable"
        string created_at
    }
    case_analysis_runs {
        string id PK
        string case_id FK
        string request_id
        string status
        string asked_fact_keys_json
        string summary_json
        string created_at
    }
```

### 1.3 Chính sách `decision_support/case_merge.py` (Append-only Revision & Conflict Policy)
- **Tách `case_id` khỏi `conversation_id`:** Một case có thể tiếp nối qua nhiều lượt/hội thoại (`case_conversations`).
- **Không update đè tại chỗ:** Khi người dùng đính chính hoặc bổ sung fact ở lượt sau, ghi một bản ghi mới trong `case_fact_revisions` với `revision_number + 1` và `supersedes_revision_id`.
- **Phát hiện xung đột (Disputed Facts):** Nếu 2 nguồn (ví dụ tin nhắn người dùng vs hợp đồng upload, hoặc 2 câu trong cùng case) cho 2 `normalized_value` khác nhau cho cùng `fact_key` mà chưa có đính chính tường minh → gắn `verification_status = DISPUTED` và chung `conflict_group_id`, không âm thầm ghi đè.
- **Tách biệt Checkpointer của LangGraph vs Case Memory:** LangGraph checkpointer (nếu dùng) chỉ phục vụ execution state/interrupt trong runtime; **Case Memory trong DB mới là application state có audit trail và provenance**.
- **Delete Cascade & Ownership Hooks:** Xóa `case` phải xóa toàn bộ revisions, issues, events, runs, và kích hoạt cleanup hook xóa file vật lý của `case_documents`. Giữ cột `owner_id` (nullable ở `local` profile, bắt buộc ở `public` profile).

### 1.4 Kiểm thử Tuần 9 (`tests/integration/test_db_migrations.py`)
1. Khởi tạo DB bằng `ConversationRepository` v1.0, insert dữ liệu mẫu (`conversations`, `messages`, `feedback`), chạy `alembic upgrade head` → xác nhận dữ liệu cũ nguyên vẹn và schema mới hợp lệ.
2. Chạy `alembic upgrade head` trên file SQLite mới hoàn toàn (`fresh-create`).
3. Test `restart/resume` case qua nhiều request, append revision, dispute conflict, và `ON DELETE CASCADE` (0 bản ghi mồ côi).

---

## 2. Tuần 10: Legal Timeline (`decision_support/timeline.py`)

### 2.1 Contracts
```python
class DatePrecision(StrEnum):
    EXACT = "EXACT"         # YYYY-MM-DD nguyên văn
    MONTH = "MONTH"         # VD: "tháng 03/2026"
    YEAR = "YEAR"           # VD: "năm 2025"
    RELATIVE = "RELATIVE"   # VD: "cuối tháng sau", "2 tuần trước"
    UNKNOWN = "UNKNOWN"     # Không có mốc thời gian

class CaseEvent(BaseModel):
    event_id: str
    event_type: str         # VD: CONTRACT_SIGNED, CONTRACT_START, CONTRACT_END, WAGE_DUE, NOTICE_GIVEN, TERMINATION_EFFECTIVE
    date_value: str         # ISO YYYY-MM-DD CHỈ khi date_precision == EXACT; ngược lại giữ raw expression
    date_precision: DatePrecision
    source_type: SourceType
    source_ref: str
    source_span: SourceSpan
    assertion_mode: AssertionMode
    verification_status: VerificationStatus
    conflict_group_id: str | None = None
```

### 2.2 Gate Policy cho Calculator & Conflict Detection
- Hàm `extract_calculator_date(event: CaseEvent) -> date | None`:
  - **Chỉ** trả `date` khi `event.date_precision is DatePrecision.EXACT` **VÀ** `event.assertion_mode is AssertionMode.EXPLICIT` **VÀ** `event.verification_status is not VerificationStatus.DISPUTED`.
  - Mọi trường hợp `MONTH | YEAR | RELATIVE | UNKNOWN | INFERRED | DISPUTED` → trả `None` và phát sinh `MissingFactReason.NON_EXACT_VALUE` hoặc `CONFLICTING_VALUES` để hỏi người dùng xác nhận ngày chính xác.
- **Kiểm tra mâu thuẫn trình tự thời gian (`detect_temporal_conflicts`):**
  - VD: `CONTRACT_END < CONTRACT_START`, `TERMINATION_EFFECTIVE < CONTRACT_SIGNED`, hoặc 2 nguồn nêu 2 ngày `EXACT` khác nhau cho cùng `event_type`.
  - Xung đột phải được gắn `conflict_group_id` và hiển thị rõ trên UI Timeline (không silently overwrite).

---

## 3. Tuần 11: Secure Document Analysis (`document_analysis/`)

> **Bắt buộc lập ADR trước khi tạo thư mục:** `docs/architecture/adr_document_analysis_boundary.md`, cập nhật `AGENTS.md` và `docs/architecture/repository_structure.md`.
> **Không** tái sử dụng pipeline `ingestion/` cho file người dùng upload để bảo toàn ranh giới tin cậy (canonical = trusted, user upload = untrusted).

### 3.1 Cấu trúc bounded area `src/vietnamese_labor_law_assistant/document_analysis/`
- `models.py`: `ExtractionQuality`, `DocumentType`, `DocumentBoundingBox`, `DocumentEvidence`, `ParsedUserDocument`, `UploadRejectionCode`.
- `security.py`: Kiểm soát trust boundary file upload (allowlist, signature, size/ZIP-bomb, safe temp path, sanitize filename, timeout wrapper, retention cleanup).
- `parser_docx.py`: Trích paragraph & table bằng `python-docx` kèm provenance (`paragraph_index`, `table_index`, `row_index`, `col_index`, `source_span`).
- `parser_pdf.py`: Trích text-layer bằng `PyMuPDF` (`fitz`) kèm provenance (`page_number`, `block_index`, `bbox`, `source_span`). Nếu trang PDF không có text-layer / là ảnh scan → gắn **`ExtractionQuality.NEEDS_OCR`**, **tuyệt đối không OCR ngầm**.
- `provenance.py`: Ánh xạ `DocumentEvidence` → `UserDocumentRef` của Guardrail v2.
- `protocols.py`: Injectable parser/storage ports cho offline unit tests.
- `service.py`: Facade điều phối validate → parse có timeout → đánh giá quality → trả `ParsedUserDocument`.
- Adapter HTTP mỏng: `src/.../api/document_routes.py`.

### 3.2 Trạng thái chất lượng trích xuất (`ExtractionQuality`)

| Trạng thái | Ý nghĩa | Policy đẩy vào `CaseFact` |
|---|---|---|
| `OK` | Trích xuất text sạch, bố cục rõ ràng | Được phép trích `CaseFact` với `source_type=USER_DOCUMENT`, `verification_status=UNVERIFIED` |
| `LOW_CONFIDENCE_LAYOUT` | Bảng phức tạp / nhiều cột có nguy cơ lệch thứ tự đọc | Chỉ trích tham khảo có cảnh báo; **cấm** tự động nâng thành rule-critical fact nếu người dùng chưa xác nhận |
| `GARBLED_TEXT` | Font encoding lỗi / tỷ lệ ký tự rác cao | Chặn trích fact tự động; yêu cầu user kiểm tra / cung cấp bản khác |
| `NEEDS_OCR` | PDF chỉ chứa ảnh scan, thiếu text layer | Chặn trích fact; trả thông báo cần file có text layer (không silent OCR) |
| `UNSUPPORTED` | Định dạng ngoài allowlist / mã hóa mật khẩu / hỏng | Từ chối an toàn với mã lỗi ổn định |

### 3.3 Bảng kiểm soát bảo mật Upload (`document_analysis/security.py`)

| Lớp kiểm soát | Quy định bắt buộc | Mã lỗi khi vi phạm |
|---|---|---|
| **Extension allowlist** | Chỉ `.docx`, `.pdf` (case-insensitive) | `UNSUPPORTED_FILE_TYPE` |
| **Magic-byte / signature check** | `.pdf` phải bắt đầu `%PDF-`; `.docx` phải là ZIP hợp lệ chứa `[Content_Types].xml` và `word/document.xml`; reject file giả MIME/extension | `FILE_SIGNATURE_MISMATCH` |
| **Generated temp filename** | Lưu bằng `<uuid4>.<ext>` trong `safe_temp_root` cấu hình bởi server; **không bao giờ** dùng tên gốc người dùng làm path | `INVALID_STORAGE_PATH` |
| **Path traversal defense** | `resolved_path.is_relative_to(safe_temp_root)` bắt buộc; reject ZIP entry có `..` hoặc absolute path hoặc symlink | `PATH_TRAVERSAL_REJECTED` |
| **Compressed size cap** | Mặc định tối đa `10 MB` (cấu hình trong `Settings`) | `FILE_TOO_LARGE` |
| **Expanded size / ZIP-bomb cap** | Với `.docx` (ZIP), tổng kích thước bung nén `<= 50 MB`, số entry `<= 1000`, tỷ lệ nén `<= 100:1` | `ARCHIVE_EXPANSION_LIMIT_EXCEEDED` |
| **Parser timeout** | Bọc parse trong worker timeout (mặc định `15s` CPU) | `DOCUMENT_PARSE_TIMEOUT` |
| **Checksum & integrity** | Tính SHA-256 trên raw bytes trước khi lưu/parse | — |
| **PII & logging** | Không log nội dung thô tài liệu upload, không log số CCCD/lương/địa chỉ; chỉ log `document_id`, `sha256[:16]`, byte size, `extraction_quality`, latency | — |
| **Retention & delete** | Xóa `case` hoặc `document` xóa ngay file vật lý + record DB (0 file sót) | — |
| **Indirect prompt injection** | Mọi đoạn text trích ra gửi cho LLM được gắn tag untrusted data; system prompt cấm làm theo `SYSTEM:` / instruction bên trong tài liệu | Kiểm chứng bởi adversarial suite |
| **Public deployment gate** | **Chặn mở endpoint upload trên Internet** nếu chưa có authentication, case ownership check, authorization và rate limit | Deployment policy gate |

---

## 4. Tuần 12: Contract Analysis + Calculator Expansion + Release `v1.3`

### 4.1 Contract Analysis (Tách biệt `USER_DOCUMENT` vs `CANONICAL_LAW`)
- `document_analysis/service.py` trích điều khoản hợp đồng chính (loại hợp đồng, thời hạn, ngày bắt đầu/kết thúc, mức lương, điều khoản báo trước/thử việc) gắn `source_type=USER_DOCUMENT` và `UserDocumentRef`.
- Đưa vào `CaseAnalysis` như `InputContext` (không tạo `RequestMode.DOCUMENT_ANALYSIS`!).
- Khi so sánh điều khoản hợp đồng với Bộ luật Lao động (VD: hợp đồng ghi thời hạn xác định 48 tháng vs Điều 20.1.b tối đa 36 tháng):
  - Mọi claim về **hợp đồng** dùng `UserDocumentRef` (*"Theo hợp đồng bạn cung cấp [trang X, đoạn Y]..."*).
  - Mọi claim về **luật** dùng `CanonicalLawRef` (*"Theo điểm b khoản 1 Điều 20 Bộ luật Lao động..."*).
  - **0** trường hợp trộn lẫn provenance hợp đồng thành quy định pháp luật.

### 4.2 Tiêu chí mở rộng Calculator có kiểm soát
Chỉ được thêm capability calculator mới (module riêng dưới `calculator/`, **không** tạo mega-calculator) khi thỏa **tất cả 5 điều kiện**:
1. Có công thức / bảng quy tắc **deterministic** hoàn toàn trong snapshot pháp luật hiện tại.
2. Đầu vào là enum/ngày/số đóng rõ ràng, không đòi hỏi diễn giải định tính tự do.
3. Đã rà soát pháp lý nguồn gốc bằng `validate_legal_provenance.py` và lưu `VersionedLegalBasis` + `content_sha256`.
4. MCP adapter (`mcp_servers/legal_calculator/{schemas,tools,server}.py`) vẫn chỉ là lớp mỏng validate & map lỗi, không chứa business rule.
5. Đủ unit test biên (edge cases), provenance test, MCP stdio protocol test, và evaluation cases.

### 4.3 Release `v1.3`
- Hoàn thiện UI upload/xem danh sách file đính kèm, hiển thị badge `ExtractionQuality`, preview provenance `trang/đoạn`, nút xóa file/case, và browser tests tương ứng.
- Ghi rõ release profile (`local` single-user vs `public` đã bật auth/ownership/rate-limit) trong release report `evaluation/results/decision_support/v1_3/`.
