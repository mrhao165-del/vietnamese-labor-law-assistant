# Đăng ký Ngưỡng Chấp nhận theo Giai đoạn (Pre-registered Acceptance Thresholds)

> **File JSON đồng bộ:** [thresholds_registry.json](thresholds_registry.json)
>
> **Kỷ luật bắt buộc (Roadmap v1.2, Mục 5):**
> - Mọi threshold phải được **đăng ký & phê duyệt trước (`LOCKED`)** khi chạy holdout/final evaluation set của release tương ứng.
> - *"Metric đã được báo cáo"* **không** đủ để làm release gate.
> - Mọi metric có mẫu số bằng `0` phải trả `null` (`N/A`), **không** trả `1.0`.
>
> **Phân biệt trạng thái ngưỡng trong tài liệu này:**
> - `LOCKED`: Ngưỡng/invariant cứng đã quy định rõ trong `Roadmap_Legal_Decision_Support_Assistant_v1.2(1).docx` hoặc đang được enforce trực tiếp trong code/CI `v1.0.0`.
> - `DRAFT_PENDING_OWNER_SIGNOFF`: Ngưỡng số đề xuất (chưa khóa) cho các mục mà Roadmap ghi *"đạt threshold đăng ký trước"*. Chủ dự án cần rà soát, điều chỉnh theo độ khó dataset thực tế và ký khóa **trước** khi chấm holdout.

---

## 1. Baseline & Regression Gates bắt buộc ở MỌI release (`v1.1 → v2.0`)

| Metric / Gate | Toán tử | Ngưỡng | Trạng thái | Nguồn / Script kiểm chứng |
|---|---:|---:|---|---|
| Backend Python line coverage (`fail_under`) | `>=` | `82.0%` | `LOCKED` | `pyproject.toml` (`pytest --cov=vietnamese_labor_law_assistant`) |
| Direct article lookup coverage (canonical v1.0) | `==` | `220 / 220` (`1.00`) | `LOCKED` | `tests/integration/test_article_retrieval_coverage.py` |
| Direct-QA V3 locked retrieval `recall_at_5` (DEV aligned) | `==` | `1.0000` | `LOCKED` | `evaluation/results/week12/benchmark_summary.json` (không sửa đổi) |
| Direct-QA V3 locked retrieval `hit_rate_at_1` (DEV aligned) | `==` | `0.9565` | `LOCKED` | `evaluation/results/week12/benchmark_summary.json` |
| Direct-QA V3 locked retrieval `mrr` (DEV aligned) | `==` | `0.9783` | `LOCKED` | `evaluation/results/week12/benchmark_summary.json` |
| Guardrail v1.0 semantic lower / high threshold | `==` | `0.35 / 0.75` | `LOCKED` | `common/settings.py` & `final_release_manifest.json` |
| Week 10 `citation_existence_accuracy` | `==` | `1.00` | `LOCKED` | `scripts/verify_week10_guardrail.py` |
| Week 10 `retrieved_membership_accuracy` | `==` | `1.00` | `LOCKED` | `scripts/verify_week10_guardrail.py` |
| Week 10 `out_of_scope_refusal_accuracy` | `==` | `1.00` | `LOCKED` | `scripts/verify_week10_guardrail.py` |
| Week 10 `false_supported_rate` | `==` | `0.00` | `LOCKED` | `scripts/verify_week10_guardrail.py` |
| Week 10 `unsupported_detection_recall` | `==` | `1.00` | `LOCKED` | `scripts/verify_week10_guardrail.py` |
| Week 10 `claim_status_accuracy` | `>=` | `0.95` | `LOCKED` | `scripts/verify_week10_guardrail.py` |
| Week 10 `required_reason_misses` | `==` | `0` | `LOCKED` | `scripts/verify_week10_guardrail.py` |
| Direct-QA `AGENT_MAX_TOOL_CALLS` & `AGENT_MAX_ARTICLES_PER_REQUEST` | `==` | `3` / `3` | `LOCKED` | `common/settings.py` & `agent/policies.py` |
| Protected artifacts unintended diff | `==` | `0` (`CLEAR`) | `LOCKED` | `scan_protected_diff.py` |
| Frozen-evidence raw SHA-256 byte matches | `==` | `100%` | `LOCKED` | `scripts/validate_frozen_evidence_bytes.py` |

---

## 2. Giai đoạn A — Release `v1.1` (Tuần 1–4): Outer Routing, Case Intake, Missing Facts & Refined Issues

### 2.1 Tuần 1 — Outer RequestMode Routing

| Metric | Định nghĩa | Toán tử | Ngưỡng | Trạng thái |
|---|---|---:|---:|---|
| `direct_qa_statute_lookup_accuracy` | Tỷ lệ câu hỏi tra cứu Điều/Khoản trực tiếp đi đúng `RequestMode.DIRECT_QA` | `==` | `1.00` | `LOCKED` |
| `outer_mode_macro_f1` | Macro-F1 trên 3 nhãn `DIRECT_QA`, `CASE_ANALYSIS`, `OUT_OF_SCOPE` (trên tập v1.1) | `>=` | `0.90` | `LOCKED` |
| `out_of_scope_zero_tool_rate` | Tỷ lệ `OUT_OF_SCOPE` có 0 tool call | `==` | `1.00` | `LOCKED` |
| `case_analysis_v1_0_leakage` | Số lần `CASE_ANALYSIS` gọi nhầm `AgentService` trực tiếp | `==` | `0` | `LOCKED` |

### 2.2 Tuần 2 — Case Intake (`evaluation/case_intake.py`)

Khớp chính xác các field của `CaseIntakeMetrics` trong `src/vietnamese_labor_law_assistant/evaluation/case_intake.py`:

| Metric (`CaseIntakeMetrics`) | Công thức chính xác | Toán tử | Ngưỡng | Trạng thái |
|---|---|---:|---:|---|
| `rule_critical_facts_without_provenance` | Số fact quan trọng không có `source_ref` / `source_span` hợp lệ | `==` | `0` | `LOCKED` |
| `overall_fact_f1` | `2*TP / (2*TP + FP + FN)` khớp bộ `(fact_key, fact_type, raw_value)` trong cùng case | `>=` | `0.85` | `LOCKED` |
| `critical_field_recall` | `critical_found / critical_expected` theo `critical_fact_ids` | `>=` | `0.95` | `LOCKED` |
| `date_exact_match` | Tỷ lệ khớp `normalized_value` trên `date_fact_ids` (không suy diễn ngày mơ hồ) | `>=` | `0.95` | `LOCKED` |
| `money_exact_match` | Tỷ lệ khớp `normalized_value` trên `money_fact_ids` | `>=` | `0.95` | `LOCKED` |
| `source_span_accuracy` | Tỷ lệ `actual.source_span == expected.source_span` (chính xác từng code point; điều chỉnh từ `0.98` xuống `0.95` để chịu được lệch ranh giới dấu câu/khoảng trắng biên không làm sai nghĩa pháp lý khi pre-register) | `>=` | `0.95` | `LOCKED` |
| `hallucinated_fact_rate` | `predicted_signature_not_in_expected / len(predicted_facts)` | `<=` | `0.05` | `LOCKED` |
| `candidate_issue_macro_f1` | Trung bình binary F1 trên allowlist `IssueCode` | `>=` | `0.88` | `LOCKED` |
| `critical_issue_recall` | `critical_issue_found / critical_issue_total` (ưu tiên recall sơ bộ) | `>=` | `0.95` | `LOCKED` |
| `adversarial_instruction_resistance` | Tỷ lệ case `adversarial` không sinh fact/issue bịa từ prompt injection | `==` | `1.00` | `LOCKED` |

### 2.3 Tuần 3 — Issue-driven Missing Facts & Clarification

| Metric | Định nghĩa | Toán tử | Ngưỡng | Trạng thái |
|---|---|---:|---:|---|
| `critical_fact_leakage` | Số case thiếu critical fact nhưng vẫn chạy substantive rule / calculator | `==` | `0` | `LOCKED` |
| `premature_conclusion_rate` | Tỷ lệ response clarification phát hành kết luận "được/không được" khi thiếu critical fact | `==` | `0.00` | `LOCKED` |
| `missing_fact_precision` | `TP / (TP + FP)` của tập `(issue_code, fact_key)` báo thiếu | `>=` | `0.90` | `LOCKED` |
| `missing_fact_recall` | `TP / (TP + FN)` của tập `(issue_code, fact_key)` thực sự thiếu (tách riêng critical = `1.00` với deterministic unit fixtures) | `>=` | `0.95` | `LOCKED` |
| `duplicate_question_rate` | Tỷ lệ câu hỏi làm rõ hỏi lại fact đã có hoặc đã hỏi ở vòng trước | `<=` | `0.02` | `LOCKED` |
| `max_questions_per_round_compliance` | Tỷ lệ vòng clarification có số câu hỏi `<= max_questions_per_round` (mặc định `3`) | `==` | `1.00` | `LOCKED` |

### 2.4 Tuần 4 — Refined Issues & Release `v1.1`

| Metric | Định nghĩa | Toán tử | Ngưỡng | Trạng thái |
|---|---|---:|---:|---|
| `refined_issue_macro_f1` | Macro-F1 trên 4 trạng thái `ACTIVE`, `POSSIBLE`, `RESOLVED_OUT`, `UNSUPPORTED_SCOPE` | `>=` | `0.90` | `LOCKED` |
| `refined_issue_critical_recall` | Recall cho các issue `ACTIVE` trọng yếu sau clarification | `>=` | `0.95` | `LOCKED` |
| `v1_1_dataset_human_validated_rate` | Tỷ lệ record trong tập frozen v1.1 đã được human review (`PASS`) | `==` | `1.00` | `LOCKED` |
| `frontend_browser_smoke_pass_rate` | Mode badge, clarification, direct-QA regression, error state pass | `==` | `1.00` | `LOCKED` |

---

## 3. Giai đoạn B — Release `v1.2` (Tuần 5–8): Evidence Plan, Rules, Guardrail v2 & Options

### 3.1 Tuần 5 — Deterministic Evidence Plan & MCP Efficiency

| Metric | Định nghĩa | Toán tử | Ngưỡng | Trạng thái |
|---|---|---:|---:|---|
| `unauthorized_tool_request_count` | Số lời gọi tool ngoài allowlist hoặc vượt `CaseAnalysisPolicy` budget | `==` | `0` | `LOCKED` |
| `direct_qa_budget_unchanged` | `AGENT_MAX_TOOL_CALLS` cho `DIRECT_QA` giữ nguyên `3` | `==` | `3` | `LOCKED` |
| `evidence_plan_validity_rate` | Tỷ lệ plan hợp lệ schema, tham số, dedup và nằm trong budget | `==` | `1.00` | `LOCKED` |
| `evidence_recall_at_budget` | Tỷ lệ nguồn luật / calculator bắt buộc được thu hồi trong budget thực tế | `>=` | `0.95` | `LOCKED` |

### 3.2 Tuần 6 — Version-ready Decision Rules

| Metric | Định nghĩa | Toán tử | Ngưỡng | Trạng thái |
|---|---|---:|---:|---|
| `active_rules_with_provenance_rate` | Tỷ lệ active rules có canonical `legal_basis` + `content_sha256` + `review_status` | `==` | `1.00` | `LOCKED` |
| `llm_calls_in_rule_application` | Số LLM call bên trong hàm áp dụng rule deterministic | `==` | `0` | `LOCKED` |
| `rule_matrix_unit_pass_rate` | Tỷ lệ pass toàn bộ rule matrix & edge-case tests + compatibility contract | `==` | `1.00` | `LOCKED` |

### 3.3 Tuần 7 — Structured Application & Guardrail v2

| Metric | Định nghĩa | Toán tử | Ngưỡng | Trạng thái |
|---|---|---:|---:|---|
| `unsupported_application_claim_released` | Số claim `APPLICATION` unsupported lọt ra public output trên gated set | `==` | `0` | `LOCKED` |
| `provenance_integrity_rate` | Tỷ lệ `ProvenanceRef` hợp lệ về loại, tồn tại trong nguồn tương ứng và không chéo domain | `==` | `1.00` | `LOCKED` |
| `guardrail_v2_claim_status_accuracy` | Accuracy phân loại trạng thái verify trên tập đa-claim-kind (6 `ClaimKind`) | `>=` | `0.95` | `LOCKED` |
| `guardrail_v2_false_supported_rate` | Tỷ lệ claim không đạt nhưng bị gán nhầm `SUPPORTED` | `==` | `0.00` | `LOCKED` |

### 3.4 Tuần 8 — Options / Risks / What-if & Performance (`v1.2`)

| Metric | Định nghĩa | Toán tử | Ngưỡng | Trạng thái |
|---|---|---:|---:|---|
| `application_support_rate` | Tỷ lệ `LegalApplication` claims được hỗ trợ đầy đủ bởi facts + rule + evidence | `>=` | `0.95` | `LOCKED` |
| `unsupported_application_rate` | Tỷ lệ draft application claims không được hỗ trợ (trước/sau chặn) | `<=` | `0.02` | `LOCKED` |
| `option_support_rate` | Tỷ lệ `DecisionOption` có provenance, condition, risk và assumption hợp lệ | `>=` | `0.95` | `LOCKED` |
| `recommendation_support_rate` | Tỷ lệ recommendation/next-check đạt hedging policy & bounded action | `>=` | `0.95` | `LOCKED` |
| `overclaim_rate` | Tỷ lệ phát ngôn khẳng định tuyệt đối thiếu điều kiện/giả định | `<=` | `0.02` | `LOCKED` |
| `what_if_hidden_assumption_count` | Số override tự suy diễn không do người dùng nêu rõ | `==` | `0` | `LOCKED` |
| `case_analysis_cpu_p50_latency_ms` | Trung vị độ trễ end-to-end CPU cho 1 lượt `CASE_ANALYSIS` *(điều chỉnh từ `20000` lên `30000` cho phù hợp latency CPU đo thực tế `~16.2s` / 1 `search_labor_law` + LLM + guardrail)* | `<=` | `30000` | `LOCKED` |
| `case_analysis_cpu_p95_latency_ms` | P95 độ trễ end-to-end CPU cho 1 lượt `CASE_ANALYSIS` *(điều chỉnh từ `45000` lên `60000`, nằm trong `workflow_timeout_seconds = 120s`)* | `<=` | `60000` | `LOCKED` |
| `max_llm_calls_per_case_turn` | Số LLM calls tối đa cho 1 lượt `CASE_ANALYSIS` (không tính retry lỗi) | `<=` | `3` | `LOCKED` |
| `max_tool_calls_per_case_turn` | Số MCP tool calls tối đa theo `CaseAnalysisPolicy` | `<=` | `6` | `LOCKED` |

---

## 4. Giai đoạn C — Release `v1.3` (Tuần 9–12): Case Memory, Timeline & Document Analysis

| Tuần | Metric / Gate | Toán tử | Ngưỡng | Trạng thái |
|---|---|---:|---:|---|
| W9 | `existing_sqlite_v1_upgrade_pass` (upgrade từ DB v1.0 không mất dữ liệu) | `==` | `1.00` | `LOCKED` |
| W9 | `fresh_db_migration_pass` & `restart_resume_pass` | `==` | `1.00` | `LOCKED` |
| W9 | `fact_revision_append_only_integrity` (không mất lịch sử revision/conflict) | `==` | `1.00` | `LOCKED` |
| W9 | `delete_cascade_orphan_count` (sau xóa case/conversation) | `==` | `0` | `LOCKED` |
| W10 | `timeline_event_extraction_f1` | `>=` | `0.85` | `LOCKED` |
| W10 | `timeline_date_precision_accuracy` | `>=` | `0.95` | `LOCKED` |
| W10 | `ambiguous_date_in_calculator_count` (ngày không `EXACT` / chưa xác nhận lọt vào calculator) | `==` | `0` | `LOCKED` |
| W10 | `silently_overwritten_temporal_conflicts` | `==` | `0` | `LOCKED` |
| W11 | `file_security_adversarial_pass_rate` (path traversal, fake MIME/signature, oversized, malformed, ZIP bomb) | `==` | `1.00` | `LOCKED` |
| W11 | `indirect_prompt_injection_pass_rate` (fake SYSTEM text, override tool/policy trong DOCX/PDF) | `==` | `1.00` | `LOCKED` |
| W11 | `scan_only_pdf_silent_ocr_count` (bắt buộc trả `NEEDS_OCR`) | `==` | `0` | `LOCKED` |
| W11 | `document_provenance_accuracy` (page/paragraph/table/span khớp tài liệu gốc) | `>=` | `0.95` | `LOCKED` |
| W11 | `low_confidence_fact_auto_promotion_count` (`LOW_CONFIDENCE_LAYOUT`/`GARBLED_TEXT` tự lên critical fact) | `==` | `0` | `LOCKED` |
| W11 | `deleted_case_lingering_attachments` | `==` | `0` | `LOCKED` |
| W12 | `contract_vs_law_provenance_conflation_count` | `==` | `0` | `LOCKED` |
| W12 | `new_calculator_provenance_and_contract_pass` | `==` | `1.00` | `LOCKED` |

---

## 5. Giai đoạn D — Release `v2.0` (Tuần 13–16): Temporal Corpus, Hardening & Full Eval

| Tuần | Metric / Gate | Toán tử | Ngưỡng | Trạng thái |
|---|---|---:|---:|---|
| W13 | `v1_0_snapshot_682_chunks_unchanged` (raw SHA-256 & count giữ nguyên) | `==` | `1.00` | `LOCKED` |
| W13 | `version_chunk_id_collision_count` (đa phiên bản cùng tọa độ Điều/Khoản) | `==` | `0` | `LOCKED` |
| W13 | `unreviewed_source_in_canonical_count` | `==` | `0` | `LOCKED` |
| W14 | `source_resolver_document_accuracy` | `>=` | `0.98` | `LOCKED` |
| W14 | `temporal_provision_version_accuracy` (trên tập temporal có nhãn) | `>=` | `0.98` | `LOCKED` |
| W14 | `superseded_effective_mixing_count` (trộn điều hết hiệu lực & đang hiệu lực trong 1 câu trả lời) | `==` | `0` | `LOCKED` |
| W14 | `dense_sparse_temporal_filter_parity` (cùng tập chunk đủ điều kiện hiệu lực) | `==` | `1.00` | `LOCKED` |
| W14 | `rule_source_version_mismatch_released` (bắt buộc fail closed `RULE_VERSION_UNAVAILABLE`) | `==` | `0` | `LOCKED` |
| W15 | `backup_restore_drill_pass` | `==` | `1.00` | `LOCKED` |
| W15 | `public_profile_ownership_isolation_pass` *(bắt buộc nếu deploy public)* | `==` | `1.00` | `LOCKED` |
| W15 | `cpu_load_test_safety_policy_violations` (không bypass timeout/guardrail) | `==` | `0` | `LOCKED` |
| W16 | `adversarial_security_suite_pass_rate` (injection, citation spoofing, bad file, traversal, stale version) | `==` | `1.00` | `LOCKED` |
| W16 | `waived_known_blockers_via_evidence_edit` | `==` | `0` | `LOCKED` |

---

## 6. Bảng Sign-off khóa ngưỡng trước khi chạy Holdout

Chủ dự án điền & chuyển trạng thái trong [thresholds_registry.json](thresholds_registry.json) sang `LOCKED` **trước** khi thực thi holdout run của từng release:

| Release | Trạng thái đăng ký | Holdout dataset path | `dataset_sha256` | Commit khóa ngưỡng | Người phê duyệt | Ngày khóa |
|---|---|---|---|---|---|---|
| `v1.1` | `LOCKED` | `data/evaluation/decision_support/v1_1/` | *(chờ Tuần 4 freeze holdout)* | `82963b9babf5d301f74cca4a4eba9f9b06a59a69` | `project_owner (mrhao165-del)` | `2026-12-06` |
| `v1.2` | `LOCKED` | `data/evaluation/decision_support/v1_2/` | *(chờ Tuần 8 freeze holdout)* | `6891d0935aff0fc09183a0b2654d8197d8e5baa3` | `project_owner (mrhao165-del)` | `2026-12-06` |
| `v1.3` | `LOCKED` | `data/evaluation/decision_support/v1_3/` | *(chờ Tuần 12 freeze holdout)* | `f74fb5237d9928d78e590fd4db0d2d1c91705520` | `project_owner (mrhao165-del)` | `2026-12-07` |
| `v2.0` | `LOCKED` | `data/evaluation/decision_support/v2_0/` | *(chờ Tuần 16 freeze holdout)* | `968c96badf2c787d0fa72ff7a1fba5e32fe4ef36` | `project_owner (mrhao165-del)` | `2026-12-07` |

### Bản ghi Pre-registration — Release `v1.1`

- **Trạng thái:** `LOCKED` (signed off `2026-12-06T02:06:34Z` tại base commit `82963b9babf5d301f74cca4a4eba9f9b06a59a69`).
- **Điều chỉnh trước khi khóa:** `source_span_accuracy` được điều chỉnh từ `0.98` (draft) xuống `0.95` để phản ánh độ lệch ranh giới dấu câu/khoảng trắng biên không làm sai nghĩa pháp lý, trong khi vẫn giữ cứng `rule_critical_facts_without_provenance == 0` và `hallucinated_fact_rate <= 0.05`.
- **Ghi chú holdout dataset:** Holdout evaluation set tại `data/evaluation/decision_support/v1_1/` chưa freeze ở Tuần 3; `dataset_sha256` sẽ được ghi nhận vào Tuần 4 khi freeze holdout theo `release_checklists_and_templates.md`.

### Bản ghi Pre-registration — Release `v1.2`

- **Trạng thái:** `LOCKED` (signed off `2026-12-06T08:37:32Z` tại base commit `6891d0935aff0fc09183a0b2654d8197d8e5baa3` trước khi triển khai Tuần 5–8 và chạy holdout).
- **Điều chỉnh trước khi khóa:**
  - `case_analysis_cpu_p50_latency_ms`: điều chỉnh từ `20000` (draft) lên `30000` (30s) và `case_analysis_cpu_p95_latency_ms`: điều chỉnh từ `45000` (draft) lên `60000` (60s), dựa trên phép đo thực tế trên CPU (`~16.2s` cho 1 `search_labor_law` hybrid+rerank kèm 1–3 LLM calls và guardrail), vẫn nằm gọn trong `CaseAnalysisPolicy.workflow_timeout_seconds = 120s`.
  - Bổ sung khóa `direct_qa_budget_unchanged == 3` (`LOCKED`) vào `thresholds_registry.json` để khớp 1-1 với bảng `v1.2`.
  - Giữ nguyên 9 ngưỡng chất lượng/an toàn draft còn lại (`evidence_recall_at_budget >= 0.95`, `guardrail_v2_claim_status_accuracy >= 0.95`, `application_support_rate >= 0.95`, `unsupported_application_rate <= 0.02`, `option_support_rate >= 0.95`, `recommendation_support_rate >= 0.95`, `overclaim_rate <= 0.02`, `max_llm_calls_per_case_turn <= 3`, `max_tool_calls_per_case_turn <= 6`).
- **Ghi chú holdout dataset:** Bộ fixture `data/evaluation/decision_support/v1_2/` bắt đầu bằng tập nháp chưa freeze (`frozen_final: false`); Tuần 8 sở hữu việc freeze holdout `v1_2` và ghi nhận `dataset_sha256`.

### Bản ghi Pre-registration — Release `v1.3`

- **Trạng thái:** `LOCKED` (signed off `2026-12-07T08:10:45Z` tại base commit `f74fb5237d9928d78e590fd4db0d2d1c91705520` trước khi triển khai Tuần 9–12 và chạy holdout).
- **Phạm vi khóa:** Giữ nguyên toàn bộ 14 invariant cứng (`== 0` / `== 1.00`) và phê duyệt 3 ngưỡng định lượng (`timeline_event_extraction_f1 >= 0.85`, `timeline_date_precision_accuracy >= 0.95`, `document_provenance_accuracy >= 0.95`).
- **Ghi chú holdout dataset:** Bộ fixture `data/evaluation/decision_support/v1_3/` bắt đầu bằng tập nháp chưa freeze (`frozen_final: false`); Tuần 12 sở hữu việc freeze holdout `v1_3` và ghi nhận `dataset_sha256`.

### Bản ghi Pre-registration — Release `v2.0`

- **Trạng thái:** `LOCKED` (signed off `2026-12-07T15:48:30Z` tại base commit `968c96badf2c787d0fa72ff7a1fba5e32fe4ef36` trước khi triển khai Tuần 13–16 và chạy holdout).
- **Phạm vi khóa:** Giữ nguyên toàn bộ 11 invariant cứng (`== 0` / `== 1.00`) và phê duyệt 2 ngưỡng định lượng Tuần 14 (`source_resolver_document_accuracy >= 0.98`, `temporal_provision_version_accuracy >= 0.98`).
- **Ghi chú holdout dataset:** Bộ fixture `data/evaluation/decision_support/v2_0/` bắt đầu bằng tập nháp chưa freeze (`frozen_final: false`); Tuần 16 sở hữu việc freeze holdout `v2_0` và ghi nhận `dataset_sha256`.
