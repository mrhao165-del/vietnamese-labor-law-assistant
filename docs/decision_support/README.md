# Legal Decision Support Assistant — Bộ Đặc tả & Quản trị (v1.1 → v2.0)

> **Trạng thái tài liệu:** Bộ spec vận hành chuyển hóa từ `Roadmap_Legal_Decision_Support_Assistant_v1.2(1).docx` (cập nhật 20/08/2026), neo chặt theo mã nguồn thực tế tại commit `82963b9` (trên nền `v1.0.0` commit `8604a3d`).
>
> **Định vị sản phẩm:** Hệ thống hỗ trợ tra cứu và hỗ trợ ra quyết định có căn cứ, truy vết được nguồn (*source-grounded*, *human-reviewable*, *fail-closed*, *CPU-first*). Hệ thống **không** phải công ty luật, không thay thế luật sư, cơ quan có thẩm quyền hoặc quy trình thẩm định pháp lý chính thức.
>
> **Quy ước trung thực:** Mọi thành phần trong bộ tài liệu này đều được gắn nhãn rõ ràng giữa `IMPLEMENTED` (đã có trong source code), `CODE_DONE_LIVE_PENDING` (đã có code & test offline, chưa chạy đo live/review), và `PLANNED` (chưa triển khai). Tài liệu này **không** thay thế hay sửa đổi bất kỳ artefact/benchmark lịch sử nào của `v1.0.0`.

---

## 1. Mục lục bộ tài liệu

| File | Mục đích | Phạm vi |
|---|---|---|
| [roadmap_16_weeks.md](roadmap_16_weeks.md) | Master roadmap 16 tuần, 10 quyết định kiến trúc, 7 phát hiện audit source v1.0, đường găng, exit gates và hạng mục cố ý loại trừ | Tuần 1–16 (`v1.1` → `v2.0`) |
| [rules_and_governance.md](rules_and_governance.md) | Quy tắc bất biến, phân tách `RequestMode`/`AgentIntent`/`WorkflowStatus`, ma trận phụ thuộc bounded area, trust boundaries, bảo mật và Definition of Done | Toàn dự án |
| [acceptance_thresholds.md](acceptance_thresholds.md) | Danh mục công thức metric và bảng đăng ký ngưỡng chấp nhận (*pre-registered thresholds*) phân biệt `LOCKED` vs `DRAFT_PENDING_OWNER_SIGNOFF` | `v1.1`, `v1.2`, `v1.3`, `v2.0` |
| [thresholds_registry.json](thresholds_registry.json) | Bản đăng ký ngưỡng chấp nhận dạng JSON machine-readable để evaluation scripts nạp và kiểm tra tự động | `v1.1` → `v2.0` |
| [spec_phase_a_v1_1_intake_and_clarification.md](spec_phase_a_v1_1_intake_and_clarification.md) | Đặc tả chi tiết Giai đoạn A: outer routing, Case Intake, IssueRegistry + MissingFactDetector + Clarification, Refined Issues & nối `CaseGraph` (Tuần 3–4: code & offline tests hoàn tất) | Tuần 1–4 (`v1.1`) |
| [spec_phase_b_v1_2_rules_and_guardrail_v2.md](spec_phase_b_v1_2_rules_and_guardrail_v2.md) | Đặc tả chi tiết Giai đoạn B: `EvidencePlan`, `CaseAnalysisPolicy`, tối ưu MCP (Tuần 5 hoàn tất offline), version-ready `DecisionRule`, **Guardrail v2 (`ClaimVerifierRegistry` + `ProvenanceRef`)**, Options/Risks/What-if | Tuần 5–8 (`v1.2`) |
| [spec_phase_c_v1_3_memory_timeline_documents.md](spec_phase_c_v1_3_memory_timeline_documents.md) | Đặc tả chi tiết Giai đoạn C: SQLAlchemy Core + Alembic migrations, Structured Case Memory, Legal Timeline, Secure Document Analysis (`document_analysis/`), Contract Analysis & mở rộng calculator | Tuần 9–12 (`v1.3`) |
| [spec_phase_d_v2_0_temporal_corpus_and_hardening.md](spec_phase_d_v2_0_temporal_corpus_and_hardening.md) | Đặc tả chi tiết Giai đoạn D: Legal Corpus Identity v2 (5 thực thể, version-specific `chunk_id`), Temporal Retrieval & `SourceResolver`, `RuleResolver`, Production Hardening, MCP Spike & Release `v2.0` | Tuần 13–16 (`v2.0`) |
| [data_governance_policy.md](data_governance_policy.md) | Chính sách quản trị dữ liệu pháp lý, bảo vệ canonical v1.0, staging pipeline v2.0 và kỷ luật namespace đánh giá | Toàn vòng đời dữ liệu |
| [release_checklists_and_templates.md](release_checklists_and_templates.md) | Checklist Go/No-Go từng release (`v1.1`–`v2.0`), checklist chuyển tiếp Tuần 2 → Tuần 3, và templates (ADR, threshold sign-off, PR handoff) | Vận hành & phát hành |

---

## 2. Ảnh chụp tiến độ hiện tại (Tuần 1–12 `v1.1`/`v1.2`/`v1.3` + Tuần 13–15 `v2.0` offline PASS — external human review & Tuần 16 freeze holdout còn mở)

| Giai đoạn | Release | Tuần | Tên tuần | Trạng thái | Ghi chú thực tế |
|---|---|---|---|---|---|
| **A** | `v1.1` | Tuần 1 | Freeze v1.0 + Architecture Contract | `IMPLEMENTED` | `RequestMode`, `AssistantService`, `CaseGraph` skeleton, ADR và regression baseline đã commit & nối vào `POST /api/v1/chat`. |
| **A** | `v1.1` | Tuần 2 | Case Intake: Facts + Preliminary Issues | `CODE_DONE_LIVE_PENDING` | Đã có `decision_support/{enums,issues,models,protocols,intake}.py`, `evaluation/case_intake.py`, `case_intake_dev.jsonl` (10 cases). Còn `LIVE_EVAL_NOT_RUN` & `PENDING_HUMAN_REVIEW`. |
| **A** | `v1.1` | **Tuần 3** | **Issue-driven Missing Facts + Clarification** | `IMPLEMENTED` | Đã có `issue_registry.py`, `missing_facts.py`, `clarification.py`, `evaluation/case_missing_facts.py` + unit tests offline; chưa nối `CaseGraph` (Tuần 4). |
| **A** | `v1.1` | **Tuần 4** | **Refined Issues + Release v1.1** | `CODE_DONE_LIVE_PENDING` | Đã nối `CaseGraph` v1.1, `RefinedIssue`/`issue_refinement.py`, additive API (`request_mode`/`case_summary`), Frontend Mode badge/timeout sync + tests, `evaluation/case_refined_issues.py`, draft holdout & `v1_1_release_notes.md`. Còn mở: `--live` eval & independent human review trước freeze holdout (`releases.v1_1` đã `LOCKED`). |
| **B** | `v1.2` | **Tuần 5** | **Deterministic Evidence Plan + MCP Efficiency** | `IMPLEMENTED` *(offline)* | Đã khóa `releases.v1_2`; thêm `decision_support/{policies,evidence_plan}.py`, `execute_batch()` (`mcp_gateways.py`), `agent/case_evidence_executor.py`, nối optional runner vào `case_graph.py`, `evaluation/case_evidence_plan.py` & benchmark MCP session reuse. |
| **B** | `v1.2` | **Tuần 6** | **Version-ready Decision Rules** | `IMPLEMENTED` *(offline)* | Đã có `decision_support/{rules,provenance,application,service}.py` (16 active rules + SHA-256 + `v2.0` compat, 0 LLM calls), `evaluation/case_decision_rules.py`, optional `CaseRuleRunner` trong `case_graph.py` & 24-case verifier offline. |
| **B** | `v1.2` | **Tuần 7** | **Structured Application + Guardrail v2** | `IMPLEMENTED` *(offline)* | Đã có ADR `adr_guardrail_v2_provenance.md`, `guardrails/{claim_kinds,provenance,verifier_registry,decision_support}.py` (6 `ClaimKind` & 5 `ProvenanceRef`, bọc giữ nguyên `CitationGuardrailService` 0.35/0.75), `decision_support/narrative.py` (0 LLM call), optional `CaseGuardrailRunner`, `evaluation/case_guardrail_v2.py` & verifier 36 cases. |
| **B** | `v1.2` | **Tuần 8** | **Options / Risks / What-if + Release v1.2** | `OFFLINE_AND_LIVE_PASS_HUMAN_PENDING` | Đã có `options.py` (16/16 rules), `what_if.py` (domain-only), `intake.py` `GeneratedCaseIntakeResult` quote-offset resolver, nối runtime `api/dependencies.py` + `public_mapper.py`, 6-section UI + disclaimer, 28 cases nháp (`frozen_final: false`), **18/18** offline + **3/3** live CPU LLM gates `PASS` (`gemini-3.1-flash-lite`, `8/8` ok, `p50=15893.099 ms`, `p95=49818.454 ms`, `max_llm_calls=2`), và `100` dòng project-author pre-review (`76 PASS / 14 CORRECTED / 10 NEEDS_DISCUSSION`, áp dụng 14 bản sửa với archive `3ef8468`) + AI cross-check (`0` flagged) tại `data/evaluation/decision_support/v1_2/`. Còn mở: external independent human review trước freeze `dataset_sha256`. |
| **C** | `v1.3` | **Tuần 9** | **Migration Foundation + Structured Case Memory** | `IMPLEMENTED` *(offline)* | Đã khóa `releases.v1_3`, thêm `sqlalchemy` + `alembic` (manifest `../releases/v1_3_lockfile_manifest.json`), `alembic/` (`0001` baseline v1.0 + `0002` 7 bảng Case Memory + trigger `BEFORE UPDATE`), `decision_support/case_merge.py` (0 DB import), `api/{db_schema,case_models,case_repository,case_routes}.py`, nối `case_id` + multi-turn `source_texts_by_ref` qua `CaseGraph`/`Chat API`, `tests/integration/test_db_migrations.py`, và **5/5** cổng `LOCKED` Tuần 9 `PASS` (`16/16` kịch bản). |
| **C** | `v1.3` | **Tuần 10** | **Legal Timeline & Calculator Date Gate** | `IMPLEMENTED` *(offline)* | Đã có `decision_support/timeline.py` (`DatePrecision`, `CaseEvent`, `extract_calculator_date`, `detect_temporal_conflicts`, `extract_timeline_events_from_text`, 0 DB/LLM import), tích hợp vào `missing_facts.py` & `evidence_plan.py`, nối `CaseGraph`/`CaseRepository.sync_case_events`/`GET /api/v1/cases/{id}/timeline` & `CaseSummaryResponse`, UI `LegalTimelineSection.tsx` + `v1_3_timeline_ui.test.tsx`, `evaluation/case_timeline.py`, tập nháp `24` ca (`frozen_final: false`) và **4/4** cổng `LOCKED` Tuần 10 `PASS`. |
| **C** | `v1.3` | **Tuần 11** | **Secure Document Analysis** | `IMPLEMENTED` *(offline)* | Đã lập ADR [adr_document_analysis_boundary.md](../architecture/adr_document_analysis_boundary.md), thêm `pymupdf` + `python-multipart` ([v1_3_lockfile_manifest.json](../releases/v1_3_lockfile_manifest.json)), bounded area `document_analysis/` (`models`, `protocols`, 12-layer upload/XXE/ZIP-bomb/injection `security.py`, `parser_docx.py`, `parser_pdf.py` không silent OCR, `provenance.py` -> `UserDocumentRef`, zero-PII `DocumentAnalysisService`), `api/document_routes.py` (chặn `403 PUBLIC_UPLOAD_DISABLED` ở `public`), `LocalAttachmentCleanupHook` + retention purge, tập nháp `30` ca (`frozen_final: false`), và **6/6** cổng `LOCKED` Tuần 11 `PASS`. |
| **C** | `v1.3` | **Tuần 12** | **Contract Analysis + Calculator Expansion + Release v1.3** | `OFFLINE_GATES_PASS_HUMAN_REVIEW_AND_HOLDOUT_FREEZE_PENDING` | Đã bổ sung `document_analysis/contract_extractor.py`, `decision_support/contract_comparison.py` (`contract_vs_law_provenance_conflation_count == 0`), mở rộng có kiểm soát Probation Calculator Điều 25–26 (`calculator/probation.py` + `calculate_probation_terms`), hoàn thiện attachment/analysis UI (`CaseDocumentsSection.tsx` + `nginx.conf` `11m`), verifier `32` ca & tổng hợp **17/17** cổng `LOCKED` `v1.3` PASS trên `102/102` ca nháp ([v1_3_release_notes.md](../releases/v1_3_release_notes.md)); còn mở external independent human review trước freeze `dataset_sha256`. |
| **D** | `v2.0` | **Tuần 13** | **Legal Corpus Identity v2** | `IMPLEMENTED` *(offline — **Blocker #1**)* | Đã lập ADR [adr_temporal_identity_v2.md](../architecture/adr_temporal_identity_v2.md), khóa `releases.v2_0` tại `968c96b`, giữ nguyên 682 chunk `v1.0` (`labor_law_clauses.jsonl`), mở rộng `ingestion/identifiers.py` (`llp_`, `llpv_`, `llv2_`), tạo 5-entity registry (`document_registry.py`, `provision_registry.py`), staging 6-cổng & bootstrap/promotion (`versioning.py`, `scripts/stage_legal_document_v2.py`), và **3/3** cổng `LOCKED` Tuần 13 PASS trên `20/20` ca (`evaluation/corpus_identity_v2.py`). |
| **D** | `v2.0` | **Tuần 14** | **Temporal Retrieval + Source Resolution + Rule Sync** | `IMPLEMENTED` *(offline — **Blocker #2 & #3**)* | Đã bổ sung `retrieval/{temporal,source_resolver}.py` (`LegalQueryContext`, predicate `[effective_from, effective_to)` & loại `DRAFT` đồng nhất Qdrant/BM25S, `AMBIGUOUS_DOCUMENT` / partial amendment), `calculator/rule_resolver.py` & `decision_support/rule_resolver.py` (fail-closed `RULE_VERSION_UNAVAILABLE`, 0 import từ `retrieval`/`ingestion`), anti-stale-version mixing trong `guardrails/` (giữ nguyên `0.35 / 0.75`), nối `CLARIFICATION_REQUIRED` qua MCP retrieval & `AgentService`/`CaseGraph`, tập nháp `40` ca (`frozen_final: false`), và **5/5** cổng `LOCKED` Tuần 14 PASS (`evaluation/temporal_retrieval_v2.py`). |
| **D** | `v2.0` | **Tuần 15** | **Production Hardening + Observability + MCP Spike** | `IMPLEMENTED` *(offline)* | Đã bổ sung sanitized telemetry (`common/{logging,telemetry}.py`, `scripts/summarize_telemetry_logs.py`), SQLite `WAL` + migration `0003_conversation_owner_id` + online backup/restore (`api/backup_restore.py`, `scripts/backup_restore_drill.py`), HS256 Bearer JWT + strict ownership + `429`/`503` overload guards (`api/{security,rate_limit}.py`), runbooks `docs/operations/`, spike [mcp_compatibility_spike.md](../architecture/mcp_compatibility_spike.md) (giữ `mcp==1.28.1` qua hết `v2.0`, 0 dependency mới), `evaluation/hardening_v2.py` + `scripts/load_test_cpu_v2.py`, tập nháp `30` ca (`frozen_final: false`), và **3/3** cổng `LOCKED` Tuần 15 PASS. |
| **D** | `v2.0` | Tuần 16 | Full Evaluation + Release v2.0 | `PLANNED` | Holdout pre-registered gates, adversarial security set, v2.0 release manifest. |

---

## 3. Tài liệu nền tảng hiện có trong repository

- Quy tắc bắt buộc cho contributor/agent: [AGENTS.md](../../AGENTS.md)
- Tài liệu tổng quan & cách chạy as-built: [README.md](../../README.md) và [handover.md](../../handover.md)
- Cấu trúc repository & hướng phụ thuộc: [repository_structure.md](../architecture/repository_structure.md)
- Lịch sử tiến hóa kiến trúc v1.0: [design_evolution.md](../architecture/design_evolution.md)
- ADR biên giới `decision_support/` (Tuần 1): [adr_decision_support_boundary.md](../architecture/adr_decision_support_boundary.md)
- ADR Document Analysis boundary (Tuần 11): [adr_document_analysis_boundary.md](../architecture/adr_document_analysis_boundary.md)
- ADR Temporal Corpus Identity v2 (Tuần 13): [adr_temporal_identity_v2.md](../architecture/adr_temporal_identity_v2.md)
- MCP Compatibility Spike Spec 2026-07-28 (Tuần 15): [mcp_compatibility_spike.md](../architecture/mcp_compatibility_spike.md)
- Runbooks vận hành (Tuần 15): [backup_restore.md](../operations/backup_restore.md), [index_rebuild_and_checksums.md](../operations/index_rebuild_and_checksums.md), [deployment_profiles.md](../operations/deployment_profiles.md)
- ADR Claim-level citation guardrail v1.0: [adr_010_claim_level_citation_guardrail.md](../architecture/adr_010_claim_level_citation_guardrail.md)
- Hợp đồng Clarification Direct-QA v1.0: [agent_clarification_contract.md](../architecture/agent_clarification_contract.md)
- Ma trận quy tắc calculator Điều 20/35 v1.0: [week8_legal_rule_matrix.md](../week8_legal_rule_matrix.md)
- Phương pháp luận benchmark v1.0: [methodology.md](../evaluation/methodology.md)
- Đánh giá Case Intake v1.1 (Tuần 2): [case_intake_v1_1.md](../evaluation/case_intake_v1_1.md)
- Baseline hồi quy v1.0 trước khi mở v1.1: [v1_1_week1_baseline.md](../releases/v1_1_week1_baseline.md)
- Ghi chú roadmap v1.1 ban đầu (bối cảnh sau v1.0): [roadmap_v1.1.md](../roadmap_v1.1.md)
- Release notes Phase A (`v1.1`): [v1_1_release_notes.md](../releases/v1_1_release_notes.md)
- Release notes Phase B (`v1.2`): [v1_2_release_notes.md](../releases/v1_2_release_notes.md)
- Release notes Phase C (`v1.3`): [v1_3_release_notes.md](../releases/v1_3_release_notes.md)
- Báo cáo sẵn sàng v1.0.0: [v1.0.0_final_readiness.md](../releases/v1.0.0_final_readiness.md)

---

## 4. Cách sử dụng bộ tài liệu này khi triển khai

1. **Trước khi mở PR mới:** Đọc [rules_and_governance.md](rules_and_governance.md) và phần tuần tương ứng trong [roadmap_16_weeks.md](roadmap_16_weeks.md) + file `spec_phase_*.md`.
2. **Trước khi chạy holdout/final eval của một release (`v1.1`, `v1.2`, `v1.3`, `v2.0`):** Chủ dự án rà soát, chỉnh sửa nếu cần, và khóa (`LOCKED`) các ngưỡng trong [acceptance_thresholds.md](acceptance_thresholds.md) & [thresholds_registry.json](thresholds_registry.json) **trước** khi chấm holdout set.
3. **Khi phát sinh thay đổi bounded area hoặc giao thức lớn** (Guardrail v2, `document_analysis/`, Corpus Identity v2, MCP spec migration): Dùng template ADR trong [release_checklists_and_templates.md](release_checklists_and_templates.md) và cập nhật [AGENTS.md](../../AGENTS.md), [repository_structure.md](../architecture/repository_structure.md).
4. **Trước khi đóng tuần / tạo checkpoint Git:** Hoàn tất checklist DoD & chạy quality gate + protected-artifact guard + release validator (`scripts/validate_week12_release.py` kiểm tra mọi local markdown link trong `docs/`).
