# Đặc tả Kỹ thuật Giai đoạn D (`v2.0` — Tuần 13–16): Temporal Multi-document Corpus, Rule Sync & Production Hardening

> **Trạng thái:** Tuần 13 (`IMPLEMENTED` *offline* — **Blocker #1** hoàn tất: ADR [adr_temporal_identity_v2.md](../architecture/adr_temporal_identity_v2.md), khóa `releases.v2_0` tại `968c96b`, `ingestion/{identifiers,document_registry,provision_registry,versioning}.py`, `scripts/stage_legal_document_v2.py`, `evaluation/corpus_identity_v2.py`, **3/3** cổng `LOCKED` `PASS` trên `20/20` ca nháp) và Tuần 14 (`IMPLEMENTED` *offline* — **Blocker #2 & #3** hoàn tất: `retrieval/{temporal,source_resolver}.py` + parity Qdrant/BM25S, `{calculator,decision_support}/rule_resolver.py`, Guardrail v2 anti-mixing, MCP retrieval + `AgentService`/`CaseGraph` `CLARIFICATION_REQUIRED`, `evaluation/temporal_retrieval_v2.py`, `scripts/verify_v2_0_week14_temporal_retrieval.py`, **5/5** cổng `LOCKED` `PASS` trên `40/40` ca nháp); Tuần 15–16 `PLANNED`.
> **Cảnh báo Blocker:** `v2.0` **chỉ được phép** import nhiều văn bản hoặc nhiều phiên bản văn bản vào cùng retrieval index sau khi hoàn thành **đủ 3 blocker kiến trúc** dưới đây (Tuần 13–14). Không sửa hay ghi đè snapshot `v1.0` (682 chunks).

---

## 1. Tuần 13 (Blocker #1): Legal Corpus Identity v2

> **Bắt buộc lập ADR trước khi code:** `docs/architecture/adr_temporal_identity_v2.md`.
> **Vấn đề v1.0 đã audit:** `ingestion/identifiers.py:build_chunk_id()` hash `document_id|article|clause|point|segment_index|chunk_type`. Khi có 2 phiên bản của cùng văn bản, cùng tọa độ Điều/Khoản sẽ tạo **trùng `chunk_id`** → `build_qdrant_point_id()` (UUIDv5) upsert **ghi đè** phiên bản cũ.

### 1.1 Mô hình dữ liệu 5 thực thể (`ingestion/document_registry.py`, `provision_registry.py`, `versioning.py`)

```mermaid
erDiagram
    LegalDocument ||--o{ LegalDocumentVersion : has_versions
    LegalDocument ||--o{ LegalProvision : defines
    LegalDocumentVersion ||--o{ LegalProvisionVersion : snapshots
    LegalProvision ||--o{ LegalProvisionVersion : evolves_into
    LegalProvisionVersion ||--o{ LegalChunk : segmented_into

    LegalDocument {
        string document_id PK "lineage identity, VD: vn_bll_2019"
        string document_number "VD: 45/2019/QH14"
        string title
        string authority "VD: Quoc hoi"
        string document_type "CODE | LAW | DECREE | CIRCULAR | CONSOLIDATED"
        string jurisdiction "VN"
    }
    LegalDocumentVersion {
        string document_version_id PK "immutable, VD: vn_bll_2019@2021-01-01"
        string document_id FK
        date promulgated_at
        date effective_from
        date effective_to "nullable if still effective"
        date consolidated_at "nullable"
        string status "EFFECTIVE | SUPERSEDED | DRAFT | PARTIALLY_AMENDED"
        string source_url
        string source_file_sha256
        string content_sha256
        string review_status "PENDING | APPROVED | REJECTED"
    }
    LegalProvision {
        string provision_id PK "stable across versions"
        string document_id FK
        int article_number
        int clause_number "nullable"
        string point_label "nullable"
    }
    LegalProvisionVersion {
        string provision_version_id PK "immutable"
        string provision_id FK
        string document_version_id FK
        date valid_from
        date valid_to "nullable"
        string content_sha256
        list amended_by "provision_version_ids"
        list supersedes "provision_version_ids"
    }
    LegalChunk {
        string chunk_id PK "version-specific immutable ID"
        string document_version_id FK
        string provision_version_id FK
        int segment_index
        string chunk_type
        string content_sha256
    }
```

### 1.2 Công thức `chunk_id` mới & Tương thích ngược `v1.0`
- **Giữ nguyên 100% 682 `chunk_id` (`ll_<32hex>`) của snapshot v1.0** trong `data/processed/labor_law_clauses.jsonl` (không rewrite lịch sử, không phá SHA-256 trong `final_release_manifest.json`).
- Hàm mới `build_versioned_chunk_id(...)` sinh ID prefix rõ ràng (VD `llv2_<sha256[:32]>`) từ khóa:
  `document_version_id | provision_version_id | segment_index | chunk_type`
- Ánh xạ backward-compatibility: snapshot v1.0 (`2026-07-10`) được đăng ký như `document_version_id = "labor_law@snapshot-2026-07-10"` trong registry mà vẫn bảo lưu `chunk_id` cũ làm legacy alias / frozen artifact.
- **Test collision bắt buộc:** Hai `LegalDocumentVersion` khác nhau có cùng `document_id`, `article_number=35`, `clause_number=1`, `segment_index=0`, `chunk_type="clause"` **bắt buộc** sinh `chunk_id` và Qdrant point UUID **khác nhau**; upsert cả hai cho tổng số point = 2 (không ghi đè).

### 1.3 Staging & Approval Workflow (`data/staging/`)
- Văn bản mới chỉ được import vào `data/staging/<import_id>/` (non-canonical).
- Quy trình promotion chi tiết nằm tại [data_governance_policy.md](data_governance_policy.md): parse → validate cấu trúc → checksum & diff/change report so với version trước → human approval (`APPROVED`) → promote vào canonical v2 registry → re-index.
- Không cho phép bật mode `"current law"` resolution khi `source_metadata` thiếu `document_number`, `authority`, `effective_from` hoặc `review_status != APPROVED`.

---

## 2. Tuần 14 (Blocker #2 & #3): Temporal Retrieval, Source Resolution & Rule Synchronization

### 2.1 `retrieval/temporal.py` — `LegalQueryContext` & Predicate thống nhất
```python
class LegalQueryContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    document_id: str | None = None
    document_version_id: str | None = None
    as_of_date: date | None = None              # Bắt buộc cho temporal query
    jurisdiction: str = "VN"
    preferred_document_types: tuple[str, ...] = ("CODE", "LAW", "DECREE", "CIRCULAR")
```

**Temporal Validity Predicate chuẩn (áp dụng đồng nhất cho Qdrant dense, BM25S sparse và direct lookup):**
```text
effective_from <= as_of_date
AND (effective_to IS NULL OR effective_to > as_of_date)
AND status != 'DRAFT'
```
- **Qdrant (`qdrant_store.py`):** Thêm payload indexes cho `document_id`, `document_version_id`, `provision_version_id`, `status`, `effective_from_ts` (hoặc ISO datetime range index theo Qdrant docs), `effective_to_ts` (và cờ `is_open_ended: bool` để xử lý `effective_to IS NULL` chính xác trong `Filter(should=...)`).
- **BM25S (`sparse.py` + `filters.py`):** Áp cùng temporal predicate **trước** khi cắt `top_k` và **trước** RRF fusion.
- **Parity test bắt buộc:** Trên cùng tập chunk multi-version và cùng `LegalQueryContext`, tập chunk ID đủ điều kiện của Qdrant filter và BM25S filter phải **trùng khớp 100%** (`dense_sparse_temporal_filter_parity == 1.0`).

### 2.2 `retrieval/source_resolver.py` — Giải quyết mơ hồ nguồn văn bản
- Nâng cấp `get_article(article_number, query_context=...)` và `get_clause(article_number, clause_number, query_context=...)` (giữ mặc định tương thích ngược khi corpus chỉ có 1 document ở test v1.0).
- Khi multi-document corpus có **>= 2 văn bản** đang hiệu lực cùng chứa `Điều N` và `query_context.document_id` không được chỉ rõ:
  - Nếu câu hỏi có alias/số hiệu rõ (VD `"Nghị định 145"`, `"Bộ luật Lao động 2019"`) → resolve deterministic theo `document_registry`.
  - Nếu **vẫn mơ hồ** → **KHÔNG** trộn chunk của nhiều văn bản; trả typed error `AmbiguousDocumentError` để Agent/CaseGraph chuyển thành `CLARIFICATION_REQUIRED` liệt kê các văn bản ứng viên.
- **Chống stale-version mixing:** Mọi response trả về kèm `document_version_id` và `effective_from / effective_to`. Guardrail kiểm tra không trộn điều khoản `SUPERSEDED` và `EFFECTIVE` như thể cùng hiệu lực tại `as_of_date`.

### 2.3 `RuleResolver` — Đồng bộ phiên bản Rule & Nguồn luật (`calculator/` & `decision_support/rules.py`)
```text
as_of_date + issue_code/tool_name
  -> SourceResolver xác định active LegalProvisionVersion(s)
  -> RuleResolver chọn DecisionRule / CalculatorRule có:
       1. valid_from <= as_of_date < valid_to (hoặc valid_to is None)
       2. legal_basis.provision_version_id khớp active provision
       3. legal_basis.content_sha256 khớp active provision.content_sha256
       4. review_status == REVIEWED_ACTIVE
  -> Nếu KHÔNG tìm thấy rule tương thích -> FAIL CLOSED: RULE_VERSION_UNAVAILABLE
```
- **Invariant:** Không bao giờ chạy một rule cũ (checksum khác / hết hạn `valid_to`) lên văn bản luật mới đã sửa đổi.

---

## 3. Tuần 15: Production Hardening, Observability & MCP Compatibility Spike

### 3.1 Observability & Structured Telemetry (`common/logging.py` + telemetry helpers)
Mọi event log đều **sanitized** (không raw prompt, không API key, không raw document PII, chỉ giữ metadata/hash/counter):
- `request_id`, `case_id` (nếu có), `request_mode`, `route`/`intent`
- `node_durations_ms` (theo từng node LangGraph)
- `model_durations_ms` (embedding, reranker, semantic scorer, LLM router/intake/answer/judge)
- `tool_durations_ms`, `tool_count`, `tool_names`, `tool_error_codes`
- `llm_call_count`, `structured_retry_count`
- `clarification_count`, `guardrail_status`, `failure_code`
- Viết helper tổng hợp báo cáo p50/p95 latency & tool distribution trực tiếp từ JSON logs (không bắt buộc cài stack enterprise ngoài Docker nếu chưa cần).

### 3.2 Operational Runbooks (`docs/operations/` — tạo ở Tuần 15)
- `backup_restore.md`: Quy trình backup/restore SQLite (online `.backup` API, không copy file nóng tùy tiện), Qdrant snapshot, BM25S manifest, và **backup/restore drill** có script/test xác minh.
- `index_rebuild_and_checksums.md`: Quy trình rebuild dense Qdrant & BM25S index, đối chiếu SHA-256 và readiness probe.
- `deployment_profiles.md`: Phân biệt cấu hình `local` vs `public` vs `scale`.

### 3.3 Public Profile Security Gate *(chỉ bắt buộc nếu deploy ra Internet)*
- Authentication & session/JWT validation (không để `/api/v1/*` open).
- Authorization & ownership enforcement: user A không thể đọc/sửa/xóa `conversation`, `case`, `feedback`, hay `case_documents` của user B.
- Rate limiting (đặc biệt cho `/api/v1/chat` và upload endpoint vì CPU reranker/LLM tốn tài nguyên).
- Secret management ngoài file `.env` trong clone.
- Concurrency policy (SQLite WAL mode + giới hạn worker ở single-service, hoặc chuyển PostgreSQL profile ở multi-worker scale).

### 3.4 CPU Load Test Protocol (`scripts/load_*` hoặc `tests/load/`)
- Kịch bản tải có kiểm soát trên CPU cho: Direct-QA (article lookup + hybrid rerank), Case Analysis, và Document Analysis upload parser.
- Xác minh under-load: không xảy ra OOM, không bypass timeout, không tắt guardrail, lỗi quá tải trả HTTP `503`/`429` với `ErrorResponse` an toàn.
- **Không** tự ý thêm Redis / Celery / Kafka / Kubernetes / Elasticsearch / Neo4j nếu profiling chưa chứng minh nhu cầu cụ thể.

### 3.5 MCP Compatibility Spike (Tách riêng khỏi Feature PR!)
- File báo cáo: `docs/architecture/mcp_compatibility_spike.md` (dùng template ADR/Spike ở [release_checklists_and_templates.md](release_checklists_and_templates.md)).
- Đánh giá thay đổi từ **Model Context Protocol spec 2026-07-28** (xu hướng stateless / no-handshake core) so với `mcp>=1.28.1,<2` hiện tại (đang dùng `session.initialize()` + stdio session trong `mcp_clients/legal_retrieval.py` & `legal_calculator.py`).
- Chỉ quyết định migrate SDK/transport sau khi có compatibility benchmark riêng; **cấm** trộn MCP migration vào PR tính năng Case Analysis.

---

## 4. Tuần 16: Full Evaluation & Release `v2.0`

### 4.1 Ma trận đánh giá tổng thể
1. **Historical regression `v1.0`:** Direct article lookup `220/220`, Week 9 (40 cases), Week 10 (40 cases, 37/37 provenance), Week 12 portfolio/frozen evidence checks.
2. **Phase regressions `v1.1–v1.3`:** Mode routing, Case Intake, Missing Facts (`critical_fact_leakage=0`), Refined Issues, Evidence Plan, Decision Rules, Guardrail v2 (`unsupported_application_claim_released=0`), Options/What-if, DB migrations (upgrade v1.0 + fresh), Legal Timeline, Document Analysis & Contract Analysis.
3. **Temporal & Multi-document evaluation `v2.0`:** `SourceResolver`, `as_of_date` provision selection, 0 superseded/effective mixing, dense/sparse filter parity, `RuleResolver` compatibility & `RULE_VERSION_UNAVAILABLE` fail-closed.
4. **Adversarial Security Suite:**
   - Direct & indirect prompt injection (từ chat và từ DOCX/PDF upload).
   - Fake `SYSTEM:` / role-escape text.
   - Citation spoofing (`chunk_id` không tồn tại / ngoài retrieved context / khác version).
   - Malformed / oversized / fake MIME / ZIP-bomb upload.
   - Path traversal attempts.
   - Stale-version mixing queries.
5. **Frontend / Browser E2E flows** + `npm run typecheck`, `lint`, `build`, `npm audit --omit dev --audit-level high`.

### 4.2 Final Release Artefacts `v2.0`
- `evaluation/results/decision_support/v2_0/`: predictions, metrics, checksums, adversarial security report, latency/cost report.
- `docs/releases/v2_0_release_checklist.md` & `docs/releases/v2_0_manifest.json`: code commit, dependency locks, datasets + SHA-256, model/provider config, pre-registered thresholds + kết quả PASS/FAIL, corpus scope, deployment profile, và known limitations (nêu rõ không phải tư vấn pháp lý).
- **Cấm tuyệt đối:** Không "waive" blocker bằng cách chỉnh sửa frozen evidence hoặc hạ ngưỡng sau khi đã xem kết quả holdout.
