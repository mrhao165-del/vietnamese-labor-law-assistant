# Checklist Phát hành & Templates Chuẩn (`v1.1 → v2.0`)

---

## 1. Checklist Chuyển tiếp ngay lúc này (Cuối Tuần 2 → Đầu Tuần 3)

### Đóng Tuần 2 (`v1.1` Case Intake)
- [x] `decision_support/{enums,issues,models,protocols,intake}.py` đã cài đặt & có unit tests offline (`test_{vocabulary,models,protocols,intake}.py`).
- [x] `evaluation/case_intake.py` & `scripts/run_case_intake_evaluation.py` đã cài đặt & có unit tests (`test_case_intake.py`).
- [x] `data/evaluation/decision_support/v1_1/case_intake_dev.jsonl` (10 cases) đáp ứng đủ coverage requirements.
- [ ] *(Tùy chọn chốt baseline Tuần 2)* Chạy `uv run python scripts/run_case_intake_evaluation.py --live` với credential hợp lệ và ghi nhận kết quả baseline.
- [ ] Rà soát & xử lý 2 file line-ending/stat trong `git status -s` (`evaluation/results/week12/release_manifest.json`, `uv.lock`) nếu cần trước commit tiếp theo.

### Mở & Hoàn thành Tuần 3 (`Issue-driven Missing Facts + Clarification`)
- [x] Tạo `src/.../decision_support/issue_registry.py` theo [spec_phase_a_v1_1_intake_and_clarification.md](spec_phase_a_v1_1_intake_and_clarification.md) (xác thực `canonical_chunk_ids` bằng `labor_law_clauses.jsonl`).
- [x] Tạo `src/.../decision_support/missing_facts.py` (pure function, xử lý đủ 5 `MissingFactReason`, bypass Điều 35.2, trigger Điều 97.4).
- [x] Tạo `src/.../decision_support/clarification.py` (gộp câu hỏi multi-issue, anti-duplicate, giới hạn `max_questions_per_round=3`, không kết luận sớm).
- [x] Tạo `src/.../evaluation/case_missing_facts.py` tính `missing_fact_precision`, `missing_fact_recall`, `duplicate_question_rate`, `critical_fact_leakage`.
- [x] Tạo unit tests offline `tests/unit/decision_support/test_{issue_registry,missing_facts,clarification}.py` và `tests/unit/evaluation/test_case_missing_facts.py`.
- [x] Xác nhận **`critical_fact_leakage == 0`** và quality gate offline PASS.

---

## 2. Release Checklists (Go / No-Go)

### 2.1 Release `v1.1` (Cuối Tuần 4 — Giai đoạn A)
- [x] **Threshold Sign-off:** Chủ dự án đã duyệt & khóa `releases.v1_1` trong [thresholds_registry.json](thresholds_registry.json) **trước** khi chạy holdout.
- [x] **v1.0 Regression (offline suite & scripts):** `220/220` direct article lookup, `DIRECT_QA` routes, combined calculator→retrieval, clarification, Week 9, Week 10, Week 12 portfolio/assets/release validators đều PASS.
- [x] **Backend v1.1:** `CaseGraph` nối hoàn chỉnh `intake -> missing_facts -> {clarification | refine_issues -> evidence_request_skeleton}` (hữu hạn, phi chu trình DAG, fail-closed, chưa phát hành recommendation mạnh).
- [x] **Live CaseIntake `--live` eval (dev + holdout):** Đã chạy `uv run python scripts/run_case_intake_evaluation.py --live` trên `gemini-3.1-flash-lite` và lưu kết quả tại `evaluation/results/decision_support/v1_1/v1_1_live_intake_{dev,holdout}.json`.
- [x] **Frontend v1.1 (live browser E2E):** Đã kiểm chứng trực tiếp trên Docker stack (`http://127.0.0.1:8080/`) với `v2_0_live_docker_e2e_smoke.json` (`5/5` PASS) & `v2_0_live_browser_e2e.json` (`all_passed: true`).
- [ ] **Metrics v1.1 (partial live gates):** *(Offline gates PASS: `missing_fact_precision/recall=1.0`, `duplicate_question_rate=0.0`, `refined_issue_macro_f1=1.0`, `refined_issue_critical_recall=1.0`, `critical_fact_leakage=0`, `premature_conclusion_rate=0.0`; live holdout intake `candidate_issue_macro_f1=0.9545 >= 0.88 PASS` & `critical_issue_recall=1.0 >= 0.95 PASS`, còn strict normalized-tuple fact extraction scores dưới ngưỡng khóa (`overall_fact_f1=0.4444`), và benchmark đa lượt `outer_mode`/`direct_qa` riêng giữ `LIVE_EVAL_NOT_RUN`.)*
- [x] **Dataset & Manifest:** *(Đã đóng băng `case_intake_dev.jsonl`, `case_intake_holdout_draft.jsonl`, `case_workflow_eval_v1_1.jsonl` (`frozen_final: true`, `human_validated: true`) với independent human review bởi `Trần Phú Hào` — dev `10 PASS`, holdout `8 PASS / 4 CORRECTED`, bundle `dataset_sha256` `37d6abdca5389a7790f680a53d4162f9c30b8959a6f1be91a57c8b8f8060478a` trong `thresholds_registry.json`, và `offline_workflow_verification.json`.)*

### 2.2 Release `v1.2` (Tuần 5–8 — Giai đoạn B)
- [x] **ADR:** Đã tạo & phê duyệt [adr_guardrail_v2_provenance.md](../architecture/adr_guardrail_v2_provenance.md) *(Tuần 7)*.
- [x] **Threshold Sign-off:** Chủ dự án đã duyệt & khóa `releases.v1_2` trong [thresholds_registry.json](thresholds_registry.json) tại commit `6891d09` trước khi triển khai Tuần 5–8 & chạy holdout.
- [x] **Evidence Plan & MCP (Tuần 5 offline):** `CaseAnalysisPolicy` tách riêng (Direct-QA giữ `max_tool_calls=3`), **`unauthorized_tool_request_count == 0`**, `evidence_plan_validity_rate == 1.0`, `evidence_recall_at_budget == 1.0` trên fixture nháp `v1_2`, `execute_batch()` & benchmark MCP session reuse đã ghi nhận tại `evaluation/results/decision_support/v1_2/`.
- [x] **Decision Rules (Tuần 6 offline):** **100%** active rules (16/16) có `VersionedLegalBasis` + `content_sha256` + `review_status == REVIEWED_ACTIVE`; `0` LLM call trong rule application; `check_rule_source_compatibility()` có test; verifier 24 cases ghi tại `evaluation/results/decision_support/v1_2/week6_decision_rules_verification.json`.
- [x] **Guardrail v2 (Tuần 7 offline):** Đủ 6 `ClaimKind` & 5 `ProvenanceRef`, bọc giữ nguyên `CitationGuardrailService` (`0.35 / 0.75`) cho `LEGAL`, **`unsupported_application_claim_released == 0`**, `provenance_integrity_rate == 1.0`, `guardrail_v2_false_supported_rate == 0.0`, verifier 36 cases ghi tại `evaluation/results/decision_support/v1_2/week7_guardrail_v2_verification.json`.
- [x] **Options / What-if (Tuần 8 offline):** `options.py` (16/16 rules), domain-only `what_if.py` (`what_if_hidden_assumption_count == 0`), đạt hedging policy (`overclaim_rate == 0.0`), nối runtime `api/dependencies.py` + `public_mapper.py` anti-leakage, Frontend 6 mục (`CaseAnalysisSections`) + disclaimer, verifier 28 cases (`frozen_final: true`, `evaluation/results/decision_support/v1_2/week8_options_whatif_verification.json`), `100` dòng independent human review do `Trần Phú Hào` ký duyệt (`86 PASS / 14 CORRECTED / 0 NEEDS_DISCUSSION` tại `v1_2_independent_review_packet.csv`, `independent_valid_rows == 100` + AI cross-check `flagged_cases == 0` tại `data/evaluation/decision_support/v1_2/metadata.json`; đã áp dụng 14 sửa đổi vào JSONL với archive `3ef8468`), **18/18** offline + **3/3** live gates (`v1_2_release_verification.json`), live Docker/browser E2E smoke `PASS`, và đã đóng băng `dataset_sha256` (`cc7a058da5570df773f5540d0aca64488256312029e04a08bd079d07d0382b2f`).
- [x] **Performance (Tuần 8 end-to-end live CPU LLM):** Đã đo thực tế trên `gemini-3.1-flash-lite` (`8/8` turns, `failed_turn_count == 0`, `6/6` full pipeline `SUPPORTED`) tại `evaluation/results/decision_support/v1_2/v1_2_live_cpu_benchmark.json`: `p50 = 15893.099 ms <= 30000 ms`, `p95 = 49818.454 ms <= 60000 ms` (`full_pipeline_only p95 = 21038.794 ms`), `max_llm_calls_per_case_turn = 2 <= 3` (`max_sdk_llm_calls_including_retries = 2`), `max_tool_calls_per_case_turn = 4 <= 6` *(đã kiểm chứng bổ sung qua live Docker/browser E2E và đóng băng holdout bởi `Trần Phú Hào`)*.

### 2.3 Release `v1.3` (Tuần 9–12 — Giai đoạn C)
- [x] **ADRs:** Đã tạo & phê duyệt [adr_persistence_case_memory.md](../architecture/adr_persistence_case_memory.md) *(Tuần 9)* + [v1_3_lockfile_manifest.json](../releases/v1_3_lockfile_manifest.json) *(cập nhật Tuần 9 & Tuần 11)* và [adr_document_analysis_boundary.md](../architecture/adr_document_analysis_boundary.md) *(Tuần 11)*.
- [x] **Threshold Sign-off:** Chủ dự án đã duyệt & khóa `releases.v1_3` trong [thresholds_registry.json](thresholds_registry.json) tại commit nền `f74fb52`.
- [x] **Migrations & Case Memory (Tuần 9 offline):** SQLAlchemy 2.0 Core + Alembic (`0001_baseline_v1_0_conversations` -> `0002_case_memory_tables` + trigger `trg_case_fact_revisions_append_only`) PASS cả `existing v1.0 DB upgrade` và `fresh-create`, downgrade/upgrade roundtrip, `decision_support/case_merge.py` (0 DB import), nối multi-conversation `case_id` + `source_texts_by_ref` qua `CaseGraph`/`POST /api/v1/chat`, `delete_cascade_orphan_count == 0` + `AttachmentCleanupHook`, và **5/5** cổng `LOCKED` Tuần 9 PASS tại `evaluation/results/decision_support/v1_3/week9_case_memory_verification.json`.
- [x] **Legal Timeline (Tuần 10 offline):** `decision_support/timeline.py` (`DatePrecision`, `CaseEventType`, `CaseEvent`, `extract_calculator_date`, `detect_temporal_conflicts`, `extract_timeline_events_from_text`, 0 DB/HTTP/LLM import), tích hợp `missing_facts.py` & `evidence_plan.py`, nối `CaseGraph` + append-only `case_events` (`sync_case_events`, `get_case_timeline`, `GET /api/v1/cases/{id}/timeline`) + `CaseSummaryResponse` + UI `LegalTimelineSection.tsx`, và **4/4** cổng `LOCKED` Tuần 10 PASS trên `24/24` ca (`timeline_event_extraction_f1=1.0`, `timeline_date_precision_accuracy=1.0`, **`ambiguous_date_in_calculator_count == 0`**, **`silently_overwritten_temporal_conflicts == 0`**) tại `evaluation/results/decision_support/v1_3/week10_timeline_verification.json`.
- [x] **Document Security (Tuần 11 offline):** Bounded area `document_analysis/` tách khỏi `ingestion/` (`models`, `protocols`, `security.py`, `parser_docx.py`, `parser_pdf.py` qua `pymupdf`, `provenance.py` -> `UserDocumentRef`, zero-PII `service.py`), `api/document_routes.py` + `LocalAttachmentCleanupHook` + `purge_expired_documents`, chặn `403 PUBLIC_UPLOAD_DISABLED` khi `deployment_profile=public`, và **6/6** cổng `LOCKED` Tuần 11 PASS trên `30/30` ca (`file_security_adversarial_pass_rate=1.0`, `indirect_prompt_injection_pass_rate=1.0`, **`scan_only_pdf_silent_ocr_count == 0`**, `document_provenance_accuracy=1.0`, **`low_confidence_fact_auto_promotion_count == 0`**, **`deleted_case_lingering_attachments == 0`**) tại `evaluation/results/decision_support/v1_3/week11_document_analysis_verification.json` (`frozen_final: true`).
- [x] **Contract Analysis & Calculator (Tuần 12 offline):** `document_analysis/contract_extractor.py`, `decision_support/contract_comparison.py` (**`contract_vs_law_provenance_conflation_count == 0`**), calculator thử việc Điều 25–26 (`calculator/probation.py` + `calculate_probation_terms`, Direct-QA giữ `max_tool_calls=3`), `17/17` cổng `LOCKED` `v1_3` PASS trên `102/102` ca ([v1_3_release_notes.md](../releases/v1_3_release_notes.md)), independent human review bởi `Trần Phú Hào` (`95 PASS / 7 CORRECTED / 0 NEEDS_DISCUSSION`), live Docker/browser E2E smoke `PASS`, và đã đóng băng `frozen_final: true` + `dataset_sha256` (`1d28cc3db95c3281565c3e327e40eb45f0c738ac1d07c7f16715a1ad6567def6`).
- [x] **Deployment Profile:** Ghi rõ `local` hay `public` trong [v1_3_release_notes.md](../releases/v1_3_release_notes.md) (`public` chặn `403 PUBLIC_UPLOAD_DISABLED` cho upload và bắt buộc `X-Owner-ID` trước khi có auth/ownership/rate-limit đầy đủ ở Tuần 15).

### 2.4 Release `v2.0` (Cuối Tuần 16 — Giai đoạn D)
- [x] **ADRs & Spike:** Đã phê duyệt [adr_temporal_identity_v2.md](../architecture/adr_temporal_identity_v2.md) *(Tuần 13)* và hoàn tất [mcp_compatibility_spike.md](../architecture/mcp_compatibility_spike.md) *(Tuần 15, giữ `mcp==1.28.1` đến hết `v2.0`, tách riêng khỏi feature PR)*.
- [x] **Threshold Sign-off:** Chủ dự án đã duyệt & khóa `releases.v2_0` trong [thresholds_registry.json](thresholds_registry.json) tại commit nền `968c96b` trước holdout và ghi nhận bundle `dataset_sha256` (`31580f4a007f28fcda85f7fa417f9d9afaac202827af9d630e491ec9545c1cc5`) sau live E2E.
- [x] **Blocker #1 (Tuần 13 offline):** Snapshot v1.0 (682 chunks) nguyên vẹn SHA-256 (`v1_0_snapshot_682_chunks_unchanged == 1.0`); `version_chunk_id_collision_count == 0`; `unreviewed_source_in_canonical_count == 0` (**3/3** cổng `LOCKED` PASS trên `20/20` ca tại `evaluation/results/decision_support/v2_0/week13_corpus_identity_verification.json`).
- [x] **Blocker #2 & #3 (Tuần 14 offline):** `source_resolver_document_accuracy=1.0 >= 0.98`; `temporal_provision_version_accuracy=1.0 >= 0.98`; `superseded_effective_mixing_count == 0`; `dense_sparse_temporal_filter_parity == 1.0`; `rule_source_version_mismatch_released == 0` (`RULE_VERSION_UNAVAILABLE` fail-closed) (**5/5** cổng `LOCKED` PASS trên `40/40` ca nháp tại `evaluation/results/decision_support/v2_0/week14_temporal_retrieval_verification.json`).
- [x] **Hardening (Tuần 15 offline):** Structured sanitized telemetry (`common/{logging,telemetry}.py`, `scripts/summarize_telemetry_logs.py`), operational runbooks (`docs/operations/{backup_restore,index_rebuild_and_checksums,deployment_profiles}.md`), SQLite `WAL` + migration `0003` + online backup/restore drill PASS (`backup_restore_drill_pass == 1.0`), public HS256 JWT + cross-owner isolation + `429`/`503` overload guards (`public_profile_ownership_isolation_pass == 1.0`), CPU load test PASS (`cpu_load_test_safety_policy_violations == 0`) — **3/3** cổng `LOCKED` PASS trên `30/30` ca nháp tại `evaluation/results/decision_support/v2_0/week15_hardening_verification.json` *(0 dependency mới)*.
- [x] **Final Eval (Tuần 16 + Live E2E + Holdout Freeze):** Toàn bộ regression `v1.0–v1.3` + temporal + hardening + **Adversarial Security Suite** (`adversarial_security_suite_pass_rate == 1.0` trên `36/36` ca, `waived_known_blockers_via_evidence_edit == 0`) PASS (**13/13** cổng `LOCKED` `releases.v2_0` PASS trên `126/126` ca); hoàn tất [v2_0_release_checklist.md](../releases/v2_0_release_checklist.md), [v2_0_manifest.json](../releases/v2_0_manifest.json), [v2_0_release_notes.md](../releases/v2_0_release_notes.md), phiếu rà soát `evaluation/review/v2_0_independent_review_packet.csv` (`Trần Phú Hào`: `116 PASS` / `10 CORRECTED` [đã sửa đủ 10/10] / `0 NEEDS_DISCUSSION`, `independent_valid_rows=126`), live Docker HTTP `5/5` + live Chromium browser E2E `all_passed: true`, và đóng băng `frozen_final: true` + `dataset_sha256` trong `thresholds_registry.json` (`RELEASE_READY_FROZEN`).

---

## 3. Lệnh kiểm tra chuẩn trước mọi Commit / Release

```powershell
# 1. Backend quality gate & canonical MCP demos
python .agents/skills/project-quality-gate/scripts/run_project_quality_gate.py

# 2. Evidence, links trong docs/ & release artifacts
uv run python scripts/validate_frozen_evidence_bytes.py
uv run python scripts/verify_week9_agent.py
uv run python scripts/verify_week10_guardrail.py
uv run python scripts/generate_week12_portfolio.py --check
uv run python scripts/generate_portfolio_assets.py --check
uv run python scripts/validate_week12_release.py

# 3. Protected diff & whitespace hygiene
git diff --check
python .agents/skills/protected-artifact-guard/scripts/scan_protected_diff.py

# 4. Docker Compose config syntax
$env:APP_ENV_FILE = '.env.example'
docker compose --env-file .env.example config --quiet

# 5. Frontend (khi có thay đổi frontend/)
Set-Location frontend
npm run typecheck
npm run lint
npm run build
npm audit --omit dev --audit-level high
Set-Location ..
```

---

## 4. Templates chuẩn

### 4.1 Template ADR (dùng cho Tuần 7, 11, 13, 15)

```markdown
# ADR: <Tiêu đề quyết định kiến trúc>

## Status
Proposed | Accepted (as of YYYY-MM-DD, commit <sha>)

## Context
- Vấn đề cụ thể phát sinh từ source code / roadmap tuần X.
- Ràng buộc v1.0 không được phá.

## Decision
- Kiến trúc, bounded area, contracts chính (Pydantic/Protocol/Schema).
- Trust boundary & dependency direction (cho phép / cấm import).

## Alternatives Considered
- Phương án A (lý do loại).
- Phương án B (lý do loại).

## Safety, Failure Semantics & Non-goals
- Fail-closed behavior khi lỗi/timeout/thiếu dữ liệu.
- Những gì cố ý CHƯA làm trong phạm vi ADR này.

## Verification & Rollback Plan
- Unit / integration / adversarial tests offline.
- Tác động đến lockfiles / migrations / protected artifacts.
```

### 4.2 Template Pre-registration Threshold Sign-off

```markdown
## Threshold Pre-registration Record — Release <v1.x>
- Date locked (UTC): YYYY-MM-DDTHH:MM:SSZ
- Owner / Approver: <name>
- Commit SHA before holdout run: <sha>
- Holdout dataset path: data/evaluation/decision_support/<v1_x>/<file>.jsonl
- Holdout dataset SHA-256: <64-hex>
- Registry updated: docs/decision_support/thresholds_registry.json (`locked: true`)
- Deviations from default draft thresholds (with rationale):
  - <metric>: <old> -> <new> — <reason>
- Declaration: Holdout set has NOT been tuned against or inspected for threshold selection.
```

### 4.3 Template Weekly PR / Change-Set Handoff

```markdown
## Summary (Roadmap Week <N> — Release <v1.x>)
- Goal: <1-2 sentences>
- Bounded area(s) touched: <e.g., decision_support, agent, api, frontend>
- Status transitions: <e.g., Tuần 3 PLANNED -> IMPLEMENTED>

## Architecture & Safety Checks
- [ ] No business logic added to api routes, mcp_servers, scripts, or frontend
- [ ] Direct-QA `AgentService`, `AgentIntent`, `WorkflowStatus`, `R2_H2_C10_O5_L512_B1` unchanged
- [ ] All new production modules have offline mirrored unit tests under `tests/unit/<area>/`
- [ ] No secrets, `.env`, or raw PII logged
- [ ] Protected artifacts untouched (or explicitly approved by owner)

## Verification Results (Report truthfully; mark unrun checks NOT_RUN)
- `ruff format --check .` / `ruff check .`: <PASS/FAIL/NOT_RUN>
- `pyright`: <PASS/FAIL/NOT_RUN>
- `pytest --cov=vietnamese_labor_law_assistant`: <X passed, Y% cov / NOT_RUN>
- `validate_frozen_evidence_bytes.py`: <PASS/FAIL/NOT_RUN>
- `validate_week12_release.py`: <PASS/FAIL/NOT_RUN>
- `scan_protected_diff.py`: <CLEAR/BLOCKED/NOT_RUN>
- Live opt-in checks (if applicable): <PASS/FAIL/NOT_RUN>
```
