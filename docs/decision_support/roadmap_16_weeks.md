# Master Roadmap 16 Tuần: Legal Decision Support Assistant (v1.1 → v2.0)

> **Nguồn gốc:** Chuyển hóa đầy đủ từ `Roadmap_Legal_Decision_Support_Assistant_v1.2(1).docx` (20/08/2026) và đối chiếu trực tiếp với mã nguồn `vietnamese-labor-law-assistant` (baseline v1.0.0 tại commit `8604a3d`, hiện trạng commit `82963b9`).
> **Mục tiêu tổng thể:** Nâng cấp từ trợ lý **Statute Lookup & Calculator v1.0** sang **Legal Decision Support Assistant** có cấu trúc (Case Analysis, provenance đa nguồn, Case Memory, Document Analysis, Temporal Multi-document Legal Corpus) mà **không phá vỡ** luồng Direct-QA và các artefact đã đóng băng của v1.0.

---

## 1. Mười quyết định kiến trúc bắt buộc (từ Audit v1.0)

| Mức | Điểm quyết định | Quyết định chuẩn v1.2 | Lý do cốt lõi |
|---|---|---|---|
| **GIỮ** | Finite LangGraph + Direct-QA Agent hiện tại | Giữ nguyên direct path; không chuyển sang Multi-Agent / ReAct tự do | Workflow pháp lý cần code path hữu hạn, kiểm toán và test offline được |
| **SỬA** | Thứ tự `Missing Facts` trước `Issue Spotting` | Đảo lại: `Case Intake (facts + candidate issues) -> IssueRegistry -> Missing Facts -> Clarification -> Refined Issues` | Required facts phụ thuộc vào issue; không thể xác định thiếu gì trước khi có candidate issue |
| **SỬA** | Route enum mới | Không thay `AgentIntent` hiện có; thêm `RequestMode` ở tầng ngoài; `CLARIFICATION_REQUIRED` giữ là `WorkflowStatus` | Bảo toàn hợp đồng backend v1.0 và tránh trộn ý định với trạng thái thực thi |
| **SỬA** | Đặt fact extraction trong `agent/` | Chuyển toàn bộ domain logic sang `decision_support/`; `agent/` chỉ giữ orchestration | Tránh biến `agent/service.py` (1219 dòng) thành giant orchestrator khó test |
| **SỬA** | Guardrail chỉ mở rộng claim enum | Thiết kế `ClaimVerifierRegistry` + typed `ProvenanceRef`; giữ `CitationGuardrailService` như verifier chuyên biệt cho `LEGAL` | Mỗi loại claim (`FACT`, `LEGAL`, `CALCULATION`, `APPLICATION`, `OPTION`, `RECOMMENDATION`) có miền provenance và luật verify khác nhau |
| **SỬA** | Case Memory không có migration | Thêm **SQLAlchemy 2.0 Core + Alembic** trước khi schema case trở thành first-class | Case Memory có nhiều bảng, revision history và ràng buộc upgrade từ SQLite v1.0 |
| **BẮT BUỘC v2** | Document-level temporal metadata | Bổ sung định danh document/provision/version; đổi `chunk_id` thành version-specific | Ngăn collision/overwrite Qdrant point UUID khi nạp nhiều phiên bản văn bản |
| **BẮT BUỘC v2** | `get_article` / `get_clause` chỉ theo số Điều | Chuyển sang contract nhận thức document / version / `as_of_date` | Tránh mơ hồ hoặc trộn nguồn khi nhiều văn bản cùng có "Điều 35" |
| **BẮT BUỘC v2** | Calculator rules gắn cứng snapshot `2026-07-10` | Version hóa `DecisionRule` cùng nguồn luật và kiểm tra tương thích rule/source | Ngăn rule deterministic chạy đúng công thức nhưng áp sai phiên bản luật |
| **SỬA** | User upload dùng chung `ingestion/` | Tạo bounded area `document_analysis/` riêng | Tách trust boundary: canonical law (`ingestion/`) = trusted, user upload = untrusted |

---

## 2. Bảy phát hiện source-code chi phối lộ trình

| # | Vị trí trong source v1.0 | Hiện trạng đã quan sát | Rủi ro khi mở rộng | Tuần xử lý |
|---|---|---|---|---|
| 1 | `src/.../ingestion/identifiers.py` (`build_chunk_id`) | Hash từ `document_id\|article\|clause\|point\|segment_index\|chunk_type`, không có version | Hai phiên bản cùng tọa độ sinh trùng `chunk_id` → `build_qdrant_point_id` (UUIDv5) upsert ghi đè vector cũ | Tuần 13 |
| 2 | `src/.../retrieval/service.py` (`get_article`, `get_clause`) | Gom mọi chunk có cùng `article_number` từ `self.chunks` | Multi-document corpus có nhiều văn bản trùng số Điều sẽ bị trộn chunk | Tuần 14 |
| 3 | `src/.../retrieval/filters.py` (`matches_filters`) & `qdrant_store.py` (`MatchValue`) | Chỉ so sánh bằng (`str(actual) != str(expected)` / `MatchValue`) | `effective_date` equality không biểu diễn được hiệu lực theo khoảng thời gian `as_of_date` | Tuần 14 |
| 4 | `src/.../guardrails/models.py` (`AtomicClaim.cited_context_ids`) | Chỉ map về `chunk_id` trong canonical legal JSONL | Không đủ để xác minh user message fact, user document fact, calculator, rule application, option, recommendation | Tuần 7 |
| 5 | `src/.../calculator/rules.py` (`SOURCE_CHUNK_*`, `SOURCE_SNAPSHOT_DATE = "2026-07-10"`) | Hard-code 4 `chunk_id` và ngày snapshot đơn | Áp logic luật cũ khi corpus chuyển sang văn bản sửa đổi/hợp nhất mới | Tuần 6 & 14 |
| 6 | `src/.../api/conversation_repository.py` (`initialize`) | Tự chạy `CREATE TABLE IF NOT EXISTS` cho 3 bảng (`conversations`, `messages`, `feedback`) | Không có lịch sử schema migration/rollback khi thêm bảng Case Memory | Tuần 9 |
| 7 | `src/.../agent/service.py` (`AgentService`) | 1219 dòng, đang sở hữu direct-QA orchestration + guardrail integration | Nhồi case-analysis logic trực tiếp sẽ phá ranh giới hồi quy v1.0 | Tuần 1 *(đã tách)* |

---

## 3. Sơ đồ luồng đích & đường găng (Critical Path)

### 3.1 Kiến trúc luồng xử lý tổng thể

```mermaid
flowchart TD
    UI["Browser / FastAPI POST /api/v1/chat"] --> AS["AssistantService (outer facade)"]
    AS --> MR["OuterRequestModeRouter (RequestMode)"]
    MR -->|"DIRECT_QA"| DQA["AgentService v1.0 (frozen direct path)"]
    MR -->|"OUT_OF_SCOPE"| OOS["Bounded Refusal + out_of_scope_verifier"]
    MR -->|"CASE_ANALYSIS"| CG["CaseGraph (finite LangGraph)"]

    DQA --> MCP["Retrieval MCP + Calculator MCP (stdio)"]
    MCP --> G1["CitationGuardrailService v1.0"]

    CG --> CI["Case Intake (1 structured LLM call): CaseFacts + CandidateIssues"]
    CI --> IR["IssueRegistry -> MissingFactDetector (pure)"]
    IR -->|"Missing critical facts"| CLR["CLARIFICATION_REQUIRED (bounded questions)"]
    IR -->|"Sufficient facts"| RI["Refined Issues (ACTIVE / POSSIBLE / RESOLVED_OUT / UNSUPPORTED_SCOPE)"]
    RI --> EP["Deterministic EvidencePlan (CaseAnalysisPolicy)"]
    EP --> MCP2["Existing Retrieval MCP + Calculator MCP"]
    MCP2 --> DR["Decision Rules (version-ready pure Python)"]
    DR --> OPT["LegalApplication + Options / Risks / What-if"]
    OPT --> G2["ClaimVerifierRegistry (Guardrail v2)"]
    G2 --> NAR["Narrative Generator -> Public Mapper"]
```

### 3.2 Đường găng 4 giai đoạn & 3 Blocker v2.0

```mermaid
flowchart LR
    PA["Giai đoạn A (Tuần 1-4): v1.1\nRequestMode + Intake + Clarification"] --> PB["Giai đoạn B (Tuần 5-8): v1.2\nEvidencePlan + Rules + Guardrail v2 + Options"]
    PB --> PC["Giai đoạn C (Tuần 9-12): v1.3\nAlembic + Case Memory + Timeline + Document Analysis"]
    PC --> B1["Blocker #1 (Tuần 13)\nVersion-specific chunk_id"]
    B1 --> B2["Blocker #2 & #3 (Tuần 14)\nTemporal Retrieval + Rule/Source Sync"]
    B2 --> PD["Tuần 15-16: v2.0\nHardening + Holdout Eval + Release"]
```

> **Điều kiện phê duyệt kiến trúc:** `v1.1–v1.3` có thể triển khai trực tiếp trên corpus snapshot v1.0 hiện tại. **`v2.0` chỉ được phép import multi-document/multi-version corpus sau khi hoàn tất cả 3 blocker** ở Tuần 13–14.

---

## 4. Lộ trình chi tiết 16 tuần

> **Quy ước ký hiệu file:** File đã tồn tại có ghi `(đã có)`; file chưa tạo ghi `(chưa tạo)` — **không** tạo thư mục rỗng hay stub code cho các tuần chưa làm.

### Giai đoạn A — Release `v1.1` (Tuần 1–4): Bảo toàn v1.0 & Structured Case Intake

| Tuần | Trạng thái | Mục tiêu & Công việc chính | File / Khu vực | Điều cấm | Exit Gate |
|---|---|---|---|---|---|
| **Tuần 1** | `IMPLEMENTED` (commit `82963b9`) | Freeze regression baseline v1.0 (220 direct articles, clause lookup, 4 routes, clarification, guardrail). Giữ `AgentIntent`/`WorkflowStatus`; thêm `RequestMode`. Tạo `AssistantService` và `CaseGraph` skeleton fail-closed. Lập ADR `decision_support/`, cập nhật `AGENTS.md`/`README.md`/docs. Dọn unused settings. | `agent/mode_routing.py` *(đã có)*, `agent/assistant_service.py` *(đã có)*, `agent/case_graph.py` *(đã có)*, `docs/architecture/adr_decision_support_boundary.md` *(đã có)*, `docs/releases/v1_1_week1_baseline.md` *(đã có)*, `tests/integration/test_direct_statute_lookup_regression.py` *(đã có)*, `tests/integration/test_week1_assistant_chat_api.py` *(đã có)* | Không nhồi case domain logic vào `agent/service.py`. | Direct-QA regression PASS; `AgentIntent`/`WorkflowStatus` không trộn; `R2_H2_C10_O5_L512_B1` & artefact lịch sử không đổi; quality gate PASS. |
| **Tuần 2** | `CODE_DONE_LIVE_PENDING` | Gộp fact extraction + candidate issue spotting vào **1 structured LLM call**. Tách `assertion_mode` (`EXPLICIT`/`INFERRED`) và `verification_status` (`UNVERIFIED`). Lưu `source_type`, `source_ref`, `source_span` (code-point offsets), `normalized_value`. Allowlist `IssueCode` multi-label. Tạo dataset v1.1 riêng & evaluator deterministic. **Còn mở:** chạy opt-in `--live` & human review nhãn. | `decision_support/{enums,models,issues,protocols,intake}.py` *(đã có)*, `evaluation/case_intake.py` *(đã có)*, `scripts/run_case_intake_evaluation.py` *(đã có)*, `data/evaluation/decision_support/v1_1/case_intake_dev.jsonl` *(đã có — 10 cases)*, `tests/unit/decision_support/test_{intake,models,protocols,vocabulary}.py` *(đã có)* | Không dùng free-form JSON parser; không đặt `confirmed=true`; không đụng dataset v1.0. | 0 rule-critical fact thiếu provenance; đo đủ overall F1, critical-field recall, date/money exact match, source-span accuracy, hallucinated-fact rate, candidate-issue macro-F1, critical-issue recall; unit test 100% offline. |
| **Tuần 3** | `IMPLEMENTED` | Xây `IssueRegistry` ổn định (required facts, critical facts, evidence needs, calculator needs, scope). Xây `MissingFactDetector` (pure function so sánh known facts vs candidate issues). Xây `clarification.py` (trả `reason_code` + `fields_needed`, ưu tiên câu hỏi có information value cao, giới hạn số câu/vòng, không hỏi lại). Định nghĩa metric `critical_fact_leakage`. *(Chưa nối runtime `CaseGraph` — thuộc Tuần 4.)* | `decision_support/issue_registry.py` *(đã có)*, `decision_support/missing_facts.py` *(đã có)*, `decision_support/clarification.py` *(đã có)*, `evaluation/case_missing_facts.py` *(đã có)*, `tests/unit/decision_support/test_{issue_registry,missing_facts,clarification}.py` *(đã có)*, `tests/unit/evaluation/test_case_missing_facts.py` *(đã có)* | Không chạy `MissingFactDetector` trước candidate issues; không dùng `INFERRED`/`UNKNOWN` fact thay critical explicit fact; không phát hành kết luận "được/không được" khi thiếu critical fact. | Missing-fact precision/recall đạt ngưỡng khóa (`v1_1` `LOCKED`); duplicate-question rate đạt ngưỡng; **`critical_fact_leakage = 0`**; không phát hành kết luận sớm. |
| **Tuần 4** | `CODE_DONE_LIVE_PENDING` | Tái kiểm chứng issue với `RefinedIssueStatus` (`ACTIVE \| POSSIBLE \| RESOLVED_OUT \| UNSUPPORTED_SCOPE`), nối finite `CaseGraph` v1.1 (`intake -> missing_facts -> {clarification | refine_issues -> evidence_request_skeleton}`), thêm additive `request_mode`/`case_summary`, Frontend Mode badge + panel tình huống + `Route` `'CASE_ANALYSIS'` + đồng bộ `timeoutMs=300_000` + `npm test` offline (0 đổi lockfile), evaluator `case_refined_issues.py`, draft holdout + `v1_1_release_notes.md`. **Còn mở:** `--live` eval & independent human review trước freeze `dataset_sha256`. | `decision_support/{issues,issue_refinement}.py` *(đã có)*, `agent/{case_graph,assistant_service}.py` *(đã có)*, `api/{chat_models,public_mapper,dependencies,main}.py` *(đã có)*, `frontend/src/...` & `frontend/tests/` *(đã có)*, `evaluation/case_refined_issues.py` *(đã có)*, `scripts/verify_v1_1_case_workflow.py` *(đã có)*, `evaluation/results/decision_support/v1_1/offline_workflow_verification.json` *(đã có)*, `docs/releases/v1_1_release_notes.md` *(đã có)* | Không ép người dùng chọn mode thủ công; chưa phát hành recommendation mạnh; không phá checksum `frontend/package-lock.json` v1.0; không tự gán human review. | Offline missing-facts & refined-issue gates PASS ngưỡng `LOCKED`, `critical_fact_leakage = 0`, `premature_conclusion_rate = 0.0`, frontend `typecheck/lint/test/build/audit` PASS, v1.0 regression PASS. |

### Giai đoạn B — Release `v1.2` (Tuần 5–8): Evidence Plan, Decision Rules, Guardrail v2 & Options

| Tuần | Trạng thái | Mục tiêu & Công việc chính | File / Khu vực | Điều cấm | Exit Gate |
|---|---|---|---|---|---|
| **Tuần 5** | `IMPLEMENTED` *(offline)* | Tạo `EvidencePlan` typed từ `IssueRegistry` (required legal sources, fact dependencies, calculator needs, dedup/coalescing). Tạo `CaseAnalysisPolicy` riêng. Áp dụng `execute_batch()` tái sử dụng 1 stdio session/server trong `mcp_gateways.py` + `CaseEvidenceExecutor`, nối optional `CaseEvidenceRunner` vào `CaseGraph`, và chạy benchmark so sánh session reuse. Ghi telemetry node/tool latency & tool count. | `decision_support/{policies,evidence_plan}.py` *(đã có)*, `agent/{mcp_gateways,case_evidence_executor,case_graph}.py` *(đã có)*, `evaluation/case_evidence_plan.py` *(đã có)*, `tests/integration/decision_support/test_week5_evidence_plan_execution.py` *(đã có)* | Không tăng `AGENT_MAX_TOOL_CALLS` toàn cục của Direct-QA; không tạo MCP server thứ 3 chỉ để "có MCP"; LLM không tự định nghĩa bằng chứng bắt buộc. | Plan validity PASS; `evidence_recall@budget` đạt ngưỡng; **`unauthorized_tool_request = 0`**; báo cáo p50/p95 evidence latency & tool-count distribution; direct-QA budget giữ nguyên (`3`). |
| **Tuần 6** | `IMPLEMENTED` *(offline)* | Tạo 16 `DecisionRule` bất biến, version-ready (`rule_id`, `rule_version`, `issue_code`, `conditions`, `required_facts`, `outcome`, `caveats`, `legal_basis` + `content_sha256`, `valid_from/to`, `review_status`). Rule application thuần Python/Pydantic (`0` LLM call, anti-leakage). Thiết kế & test hợp đồng tương thích `check_rule_source_compatibility()` cho `v2.0`, nối `CaseRuleRunner` tùy chọn vào `CaseGraph`. | `decision_support/{rules,provenance,application,service}.py` *(đã có)*, `evaluation/case_decision_rules.py` *(đã có)*, `tests/unit/decision_support/test_{rules,provenance,application,service}.py` *(đã có)*, `tests/integration/decision_support/test_week6_decision_rules_execution.py` *(đã có)* | Không để LLM áp rule trong critical path; không dùng Drools/Prolog/KG reasoner; không chỉ trỏ số Điều chung chung không checksum. | **100%** active rules có legal basis + checksum + review status; rule matrix/edge tests (24 cases) PASS; 0 LLM call trong rule application; compatibility contract có test. |
| **Tuần 7** | `IMPLEMENTED` *(offline)* | Lập ADR `adr_guardrail_v2_provenance.md` và xây **Guardrail v2**: 6 `ClaimKind` (`FACT`, `LEGAL`, `CALCULATION`, `APPLICATION`, `OPTION`, `RECOMMENDATION`), discriminated union 5 `ProvenanceRef` (`UserMessageRef`, `UserDocumentRef`, `CanonicalLawRef`, `CalculatorRef`, `DecisionRuleRef`), `ClaimVerifierRegistry` bọc tái sử dụng `CitationGuardrailService` (ngưỡng `0.35 / 0.75`), `DecisionSupportGuardrailService`, narrative builder deterministic `decision_support/narrative.py` (`0` LLM call) & hook `CaseGuardrailRunner` tùy chọn trên `CaseGraph`. | `docs/architecture/adr_guardrail_v2_provenance.md`, `guardrails/{claim_kinds,provenance,verifier_registry,decision_support}.py`, `decision_support/narrative.py`, `agent/case_guardrail_runner.py`, `evaluation/case_guardrail_v2.py` *(đã có)* | Không viết lại từ đầu `CitationGuardrailService`; không cho narrative generator phát minh citation mới; không hạ ngưỡng `0.35 / 0.75`; không tạo chu trình import `guardrails -> decision_support`. | **`unsupported_application_claim_released = 0`** (36 cases PASS); legal citation regression v1.0 PASS; `provenance_integrity_rate = 1.0`; fail-closed & không leak internal exception. |
| **Tuần 8** | `OFFLINE_AND_LIVE_PASS_HUMAN_PENDING` | Xây `DecisionOption` (`options.py`, 16/16 rules) và domain-only `what_if.py` (không thêm HTTP route), thêm `GeneratedCaseIntakeResult` quote-offset resolver (`intake.py`), nối runtime `api/dependencies.py` + anti-leakage `public_mapper.py`, 6-section UI (`CaseAnalysisSections`) + disclaimer cố định; đo live CPU LLM 8 kịch bản (`gemini-3.1-flash-lite`, `8/8` ok, `p50=15893.099 ms`, `p95=49818.454 ms`, `max_llm_calls=2`), ghi project-author pre-review `100` dòng (`76 PASS / 14 CORRECTED / 10 NEEDS_DISCUSSION`, áp dụng 14 bản sửa với archive `3ef8468`) + AI cross-check (`flagged_cases=0`), tổng hợp **21/21** gates & `v1_2_release_notes.md`. **Còn mở:** external independent human review trước freeze `dataset_sha256`. | `decision_support/{intake,options,what_if,narrative}.py`, `guardrails/verifier_registry.py`, `agent/{case_graph,case_guardrail_runner,assistant_service}.py`, `api/{dependencies,chat_models,public_mapper,main}.py`, `frontend/src/components/CaseAnalysisSections.tsx`, `evaluation/{case_options_whatif,v1_2_review_packets}.py`, `data/evaluation/decision_support/v1_2/`, `evaluation/results/decision_support/v1_2/` *(đã có)* | Không trình bày recommendation như phán quyết chắc chắn; không tạo assumption ẩn trong what-if; không tự xưng tư vấn pháp lý; không tự gán project-author làm independent reviewer hay sửa `thresholds_registry.json` trước freeze. | **18/18** offline gates + **3/3** live CPU latency/LLM-call gates (`p50=15893.099 <= 30000`, `p95=49818.454 <= 60000`, `max_llm_calls=2 <= 3`) PASS; project-author pre-review `100/100` hoàn tất; còn mở **external independent human review** trước khi freeze `dataset_sha256`. |

### Giai đoạn C — Release `v1.3` (Tuần 9–12): Case Memory, Timeline & Secure Document Analysis

| Tuần | Trạng thái | Mục tiêu & Công việc chính | File / Khu vực | Điều cấm | Exit Gate |
|---|---|---|---|---|---|
| **Tuần 9** | `IMPLEMENTED` *(offline)* | Khóa `releases.v1_3`, thêm **SQLAlchemy 2.0 Core + Alembic** (`render_as_batch=True`, manifest kế thừa `docs/releases/v1_3_lockfile_manifest.json` giữ nguyên artefact v1.0), baseline migration `0001` + `0002` (7 bảng Case Memory + trigger `trg_case_fact_revisions_append_only`), `decision_support/case_merge.py` (append-only, cross-source corroboration, `DISPUTED` conflict grouping, explicit correction), `api/{db_schema,case_models,case_repository,case_routes}.py` (`deployment_profile` ownership guard + `AttachmentCleanupHook`), nối multi-turn `case_id` & cô lập `source_texts_by_ref` trong `CaseGraph`/`BundleCaseGuardrailRunner`/`POST /api/v1/chat`, và verifier offline `16/16`. | `alembic.ini`, `alembic/` (`0001`, `0002`), `docs/architecture/adr_persistence_case_memory.md`, `docs/releases/v1_3_lockfile_manifest.json`, `decision_support/case_merge.py`, `api/{db_schema,case_models,case_repository,case_routes}.py`, `evaluation/case_memory.py`, `scripts/verify_v1_3_week9_case_memory.py`, `tests/integration/test_db_migrations.py` *(đã có)* | Không update đè fact đã ghi tại chỗ làm mất audit trail; không chuyển sang ORM nặng; không phá dữ liệu DB v1.0; không sửa manifest `v1.0.0`. | **5/5** cổng `LOCKED` Tuần 9 PASS (`16/16` cases): existing DB v1.0 upgrade PASS; fresh DB migration PASS; multi-conversation restart/resume PASS; append-only + SQLite trigger PASS; `ON DELETE CASCADE` (`0` orphans + cleanup hook) PASS. |
| **Tuần 10** | `IMPLEMENTED` *(offline)* | Xây `decision_support/timeline.py` (`DatePrecision`, `CaseEventType`, `CaseEvent`, `classify_date_expression`, `extract_calculator_date`, `detect_temporal_conflicts`, `extract_timeline_events_from_text`, `build_timeline_from_{facts,revisions}`), nối cổng ngày chính xác & phát hiện xung đột trình tự thời gian vào `missing_facts.py` & `evidence_plan.py`, bổ sung `CaseTimeline` trong `CaseGraph`, append-only `case_events` + `GET /api/v1/cases/{id}/timeline` + `CaseSummaryResponse.{timeline_events, temporal_conflicts}`, UI `LegalTimelineSection.tsx` (`v1_3_timeline_ui.test.tsx`), `evaluation/case_timeline.py`, bộ nháp `24` ca (`frozen_final: false`), và `verify_v1_3_week10_timeline.py` (**4/4** cổng `LOCKED` PASS). | `decision_support/{timeline,missing_facts,evidence_plan,clarification,intake}.py`, `agent/case_graph.py`, `api/{case_models,case_repository,case_routes,chat_models,public_mapper,main}.py`, `frontend/src/components/LegalTimelineSection.tsx`, `evaluation/case_timeline.py`, `scripts/verify_v1_3_week10_timeline.py` *(đã có)* | Không ép ngày mơ hồ/tương đối thành ngày ISO exact để đẩy vào calculator; không âm thầm ghi đè xung đột thời gian. | **4/4** cổng `LOCKED` Tuần 10 PASS (`24/24` cases): `timeline_event_extraction_f1 >= 0.85`, `timeline_date_precision_accuracy >= 0.95`, `ambiguous_date_in_calculator_count == 0`, `silently_overwritten_temporal_conflicts == 0`; temporal conflicts được hiển thị/propagate từ domain đến UI. |
| **Tuần 11** | `PLANNED` | Lập ADR và tạo bounded area **`document_analysis/`** (untrusted boundary). Hỗ trợ DOCX (`python-docx`) & text-PDF (`PyMuPDF`); scan-only trả `NEEDS_OCR`. `ExtractionQuality` (`OK \| LOW_CONFIDENCE_LAYOUT \| GARBLED_TEXT \| NEEDS_OCR \| UNSUPPORTED`). `DocumentEvidence` provenance (page/paragraph/table/block/bbox/source_span/method/quality). Upload security controls (allowlist ext, magic bytes/MIME, generated filename, compressed & expanded size cap, safe temp root, parser timeout, checksum, retention/delete, no raw PII logs). Chống indirect prompt injection. | `docs/architecture/adr_document_analysis_boundary.md`, `document_analysis/{models,parser_docx,parser_pdf,security,provenance,service,protocols}.py`, `api/document_routes.py`, `tests/unit/document_analysis/` | Không trộn user upload vào `ingestion/`; không OCR ngầm; không tin văn bản trong file là system/tool instruction; không mở upload public nếu thiếu auth/ownership/rate-limit. | Path traversal / arbitrary read test PASS; fake MIME / signature mismatch / oversized / malformed / ZIP-bomb PASS; indirect prompt injection & fake SYSTEM text PASS; delete case xóa sạch file artefact; low-confidence extraction không silently thành rule-critical fact. |
| **Tuần 12** | `PLANNED` | Trích contract clauses/facts (`USER_DOCUMENT` provenance) đối chiếu `CANONICAL_LAW`. Chỉ mở rộng calculator khi có deterministic formula, clear inputs, legal-source review, versioned provenance, unit/edge tests. Hoàn thiện UI upload/attachment & browser tests. Ghi rõ release profile (`local` vs `public`). | `document_analysis/service.py`, `calculator/*`, `mcp_servers/legal_calculator/{schemas,tools}.py`, `frontend/src/...`, `evaluation/results/decision_support/v1_3/` | Không tạo mega-calculator; không trộn lẫn điều khoản hợp đồng với quy định pháp luật; không bỏ qua public security gate nếu deploy Internet. | Mỗi calculator mới có contract/provenance tests; contract fact và legal rule tách bạch; Direct-QA, case-analysis, persistence & upload regression PASS. |

### Giai đoạn D — Release `v2.0` (Tuần 13–16): Temporal Multi-document Corpus & Hardening

| Tuần | Trạng thái | Mục tiêu & Công việc chính | File / Khu vực | Điều cấm | Exit Gate |
|---|---|---|---|---|---|
| **Tuần 13** | `PLANNED` (**Blocker #1**) | Xây **Legal Corpus Identity v2**: `LegalDocument`, `LegalDocumentVersion`, `LegalProvision`, `LegalProvisionVersion`, và version-specific `chunk_id`. Giữ nguyên snapshot v1.0 (682 chunks) bất biến. Tạo `data/staging/` + manual review gate + checksum + change report. Bổ sung source metadata chính thức trước khi bật resolution "luật hiện hành". | `ingestion/{document_registry,provision_registry,versioning}.py`, `ingestion/identifiers.py` *(mở rộng tương thích ngược)*, `data/staging/`, `docs/architecture/adr_temporal_identity_v2.md` | **BLOCKING:** Chưa sửa chunk/version identity thì cấm import multi-version vào cùng retrieval index. Không overwrite JSONL v1.0. | Old snapshot checksum & 682 chunks không đổi; version collision test PASS; 0 source vào canonical khi chưa validate + review; lineage/replacement relation test PASS. |
| **Tuần 14** | `PLANNED` (**Blocker #2 & #3**) | Tạo `LegalQueryContext` (`document_id`, `as_of_date`, preference). Áp predicate `effective_from <= as_of_date AND (effective_to IS NULL OR effective_to > as_of_date)` đồng nhất trên Qdrant payload range index, BM25 pre-fusion và lookup. `get_article`/`get_clause` nhận thức document/version/date (`CLARIFICATION_REQUIRED` nếu mơ hồ). Tạo `SourceResolver` & `RuleResolver` (fail-closed `RULE_VERSION_UNAVAILABLE`). Tạo benchmark temporal riêng. | `retrieval/{source_resolver,temporal,service}.py`, `retrieval/{filters,qdrant_store,sparse}.py`, `calculator/` & `decision_support/rules.py`, `data/evaluation/decision_support/v2_0/temporal/` | Không trộn điều khoản hết hiệu lực (*superseded*) với đang hiệu lực (*effective*) trong cùng câu trả lời; không áp rule version lệch provision version. | Document resolver PASS; provision version accuracy PASS; 0 stale-version mixing; dense/sparse temporal filter parity PASS; rule/source version consistency PASS. |
| **Tuần 15** | `PLANNED` | Hardening theo profile thực tế: DB migration integrity, backup/restore drill, FK/cascade checks, cleanup policy. Public profile: auth, ownership, authorization, rate limit, secret management. Structured telemetry events (mode/node/model/tool duration, tool count, LLM call count, clarification count, guardrail status, failure code). CPU load test. **MCP compatibility spike** tách riêng (đánh giá spec 2026-07-28). | `common/logging.py`, telemetry helpers, `docs/operations/`, `tests/load/` hoặc `scripts/load_*`, `docs/architecture/mcp_compatibility_spike.md` | Không tắt guardrail để giảm latency; không thêm Redis/Celery/Kafka/K8s/ES/Neo4j khi chưa có bằng chứng profiling; không trộn MCP migration vào feature PR. | Backup/restore drill PASS; ownership tests PASS (nếu public profile); dashboard data tái tạo được từ sanitized logs; CPU load test không phá safety/timeout policy. |
| **Tuần 16** | `PLANNED` | Chạy toàn bộ regression `v1.0` + `v1.1–v1.3`. Chấm đủ 10 nhóm capability trên frozen/holdout sets với ngưỡng đã pre-register. Chạy adversarial security set (prompt injection, citation spoofing, malformed/oversized file, path traversal, stale version mixing). Chạy frontend/browser flows & quality gate. Đóng final release manifest `v2.0`. | `evaluation/results/decision_support/v2_0/`, `docs/releases/v2_0_release_checklist.md`, `docs/releases/v2_0_manifest.json` | Không "waive" blocker bằng cách sửa frozen evidence; không dùng demo đẹp thay pre-registered threshold. | Mọi pre-registered threshold PASS; v1.0 protected regressions PASS; temporal/security/rule-version gates PASS; release notes nêu rõ corpus scope & non-legal-advice positioning. |

---

## 5. Các hạng mục cố ý KHÔNG đưa vào Core (`v1.x / v2.0`)

| Công nghệ / Mẫu thiết kế | Lý do loại trừ khỏi core | Điều kiện xem xét lại |
|---|---|---|
| Multi-Agent / CrewAI / AutoGen / recursive ReAct | Workflow pháp lý đòi hỏi đồ thị hữu hạn, deterministic, audit/test offline được | Có benchmark chứng minh vượt trội rõ rệt mà không mất khả năng fail-closed |
| External rule engine (Drools, `durable_rules`, Prolog, KG reasoner) | Tập rule hiện bounded; pure Python + Pydantic + Enum dễ review provenance & unit test hơn | Khi số rule và phụ thuộc vượt khả năng bảo trì bảng rule bất biến |
| Neo4j Knowledge Graph | Quan hệ temporal/amendment/provision biểu diễn đủ bằng canonical registry | Khi truy vấn đồ thị đa bước chứng minh nhu cầu thực tế |
| Elasticsearch / OpenSearch | Hybrid Qdrant + BM25S Underthesea đã đạt benchmark (`Recall@5=1.0`, `MRR=0.9783`) | Chỉ đổi khi có ADR retrieval mới & benchmark đầy đủ |
| Redis / Celery / Kafka | Workflow hiện synchronous và bounded | Chỉ thêm sau khi CPU load test / profiling (Tuần 15) chứng minh nút thắt throughput |
| Kubernetes | Docker Compose phù hợp local/portfolio và single-service | Chỉ thêm khi có yêu cầu triển khai phân tán thực tế |
| Silent OCR (tự động OCR ngầm file scan) | Lỗi OCR văn bản pháp lý/hợp đồng có thể dẫn tới tính toán & kết luận sai | Nếu bổ sung, phải là profile tùy chọn có đánh giá chất lượng và gắn cờ độ tin cậy |

---

## 6. Nguồn tham khảo kỹ thuật (từ Roadmap DOCX v1.2)

- LangGraph Overview & Workflows/Agents: <https://docs.langchain.com/oss/python/langgraph/overview>, <https://docs.langchain.com/oss/python/langgraph/workflows-agents>
- LangGraph Persistence / Checkpointer (execution state vs application Case Memory): <https://docs.langchain.com/oss/python/langgraph/persistence>
- Model Context Protocol Architecture & Spec 2026-07-28: <https://modelcontextprotocol.io/docs/learn/architecture>, <https://blog.modelcontextprotocol.io/posts/2026-07-28/>
- Qdrant Filtering & Payload Indexing (datetime/range predicates): <https://qdrant.tech/documentation/search/filtering/>, <https://qdrant.tech/documentation/manage-data/indexing/>
- OWASP RAG Security & LLM Prompt Injection Prevention Cheat Sheets: <https://cheatsheetseries.owasp.org/cheatsheets/RAG_Security_Cheat_Sheet.html>, <https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html>
- Tài liệu nghiên cứu trích dẫn trong roadmap: <https://arxiv.org/abs/2308.11462>, <https://arxiv.org/abs/2512.14554>
- Nguồn tra cứu văn bản pháp luật Việt Nam tham khảo: <https://vanban.chinhphu.vn/?docid=198540&pageid=27160>, <https://vbpl.moj.gov.vn/bolaodong/Pages/vbpq-luocdo.aspx?ItemID=139264>
