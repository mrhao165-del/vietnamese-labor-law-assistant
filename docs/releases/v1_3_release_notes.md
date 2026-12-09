# Release Notes — `v1.3` (Phase C: Case Memory, Legal Timeline, Secure Document Analysis & Contract Comparison)

> **Status:** `RELEASE_READY_FROZEN` (Weeks 9–12 implementation, API + Frontend attachment UI, controlled Articles 25 & 26 Probation Calculator, **102/102** cases, **17/17** `LOCKED` `v1_3` offline gates, external independent human review by `Trần Phú Hào` — `95 PASS`, `7 CORRECTED`, `0 NEEDS_DISCUSSION` — and live Docker/browser E2E smoke pass; datasets frozen with `frozen_final: true` and bundle `dataset_sha256` `1d28cc3db95c3281565c3e327e40eb45f0c738ac1d07c7f16715a1ad6567def6` in [thresholds_registry.json](../decision_support/thresholds_registry.json)).
>
> **Product positioning & corpus scope:** Preserves the conditional, unverified-fact-first decision-support design grounded in the repository's canonical Vietnamese Labor Code 2019 snapshot (`labor_law.docx`, 682 clauses / 220 articles, `2026-07-10`). Uploaded contracts and user documents are strictly quarantined as `UNTRUSTED` (`source_type=USER_DOCUMENT`) and verified separately from `CANONICAL_LAW` via Guardrail v2.

---

## 1. Deliverables Across Weeks 9–12

1. **Week 9 — Persistent Case Memory & Append-Only Fact Revisions (`IMPLEMENTED` offline — `5/5` gates PASS):**
   - SQLAlchemy Core schema & Alembic migrations (`0001` + `0002_case_memory_tables` with `render_as_batch=True` and SQLite append-only trigger `trg_case_fact_revisions_append_only`) in `api/db_schema.py`, pure merge/conflict rules in `decision_support/case_merge.py`, `api/case_repository.py`, thin `api/case_routes.py`, and multi-turn `case_id` resume in `POST /api/v1/chat`.
   - Verified across 16 cases by [verify_v1_3_week9_case_memory.py](../../scripts/verify_v1_3_week9_case_memory.py) -> [week9_case_memory_verification.json](../../evaluation/results/decision_support/v1_3/week9_case_memory_verification.json).

2. **Week 10 — Legal Timeline, DatePrecision Gate & Temporal Conflicts (`IMPLEMENTED` offline — `4/4` gates PASS):**
   - Zero-DB deterministic `decision_support/timeline.py` (`EXACT`, `MONTH`, `YEAR`, `RELATIVE`, `UNKNOWN`), calculator blocking for non-`EXACT` dates (`ambiguous_date_in_calculator_count == 0`), explicit `SAME_EVENT_DATE_CONFLICT` / timeline-order conflict detection (`silently_overwritten_temporal_conflicts == 0`), `GET /api/v1/cases/{case_id}/timeline`, and `LegalTimelineSection.tsx`.
   - Verified across 24 cases by [verify_v1_3_week10_timeline.py](../../scripts/verify_v1_3_week10_timeline.py) -> [week10_timeline_verification.json](../../evaluation/results/decision_support/v1_3/week10_timeline_verification.json).

3. **Week 11 — Secure Untrusted Document Analysis Boundary (`IMPLEMENTED` offline — `6/6` gates PASS):**
   - Dedicated `document_analysis/` bounded area isolated from canonical `ingestion/` per [adr_document_analysis_boundary.md](../architecture/adr_document_analysis_boundary.md) with 12-layer upload controls (`.docx`/`.pdf` allowlist, magic bytes, ZIP-bomb streaming limits, XXE rejection, UUID-only paths, timeout guard, zero PII logging, prompt-injection fencing, `NEEDS_OCR` with `ocr_attempted=False`), Guardrail v2 `UserDocumentRef`/`DocumentSourceRecord`, and `/api/v1/cases/{case_id}/documents` (`403 PUBLIC_UPLOAD_DISABLED` when `deployment_profile == "public"`).
   - Verified across 30 cases by [verify_v1_3_week11_documents.py](../../scripts/verify_v1_3_week11_documents.py) -> [week11_document_analysis_verification.json](../../evaluation/results/decision_support/v1_3/week11_document_analysis_verification.json).

4. **Week 12 — Contract Analysis, Controlled Probation Calculator & Release `v1.3` (`IMPLEMENTED` offline — `2/2` gates PASS):**
   - **Controlled Probation Calculator (Articles 25 & 26):** Dedicated [probation.py](../../src/vietnamese_labor_law_assistant/calculator/probation.py) enforcing 180/60/30 calendar days (`ENTERPRISE_MANAGER`, `COLLEGE_OR_HIGHER`, `INTERMEDIATE_OR_TECHNICAL`), strictly non-converted `6 working_days` (`OTHER_WORK`), exact integer/Decimal 85% wage floor (Article 26), SHA-256 rule provenance in [provenance.py](../../src/vietnamese_labor_law_assistant/calculator/provenance.py), thin MCP tool `calculate_probation_terms` in [server.py](../../src/vietnamese_labor_law_assistant/mcp_servers/legal_calculator/server.py) and [legal_calculator.py](../../src/vietnamese_labor_law_assistant/mcp_clients/legal_calculator.py), leaving Direct-QA `AgentService` (`AgentPolicy().max_tool_calls == 3`) unchanged.
   - **Contract Analysis (`USER_DOCUMENT` vs `CANONICAL_LAW`):** [contract_extractor.py](../../src/vietnamese_labor_law_assistant/document_analysis/contract_extractor.py) extracts `UNVERIFIED` clauses; [contract_comparison.py](../../src/vietnamese_labor_law_assistant/decision_support/contract_comparison.py) compares duration (Art 20), probation duration/wage (Art 25–26), and notice (Art 35) against canonical law with Guardrail v2 verification and `detect_provenance_conflations(...)` (`contract_vs_law_provenance_conflation_count == 0`), exposed at `GET /api/v1/cases/{case_id}/documents/{document_id}/analysis` and passed into `CaseAnalysis` `InputContext` in `POST /api/v1/chat` without creating `RequestMode.DOCUMENT_ANALYSIS`.
   - **Frontend Attachment UI & Nginx:** [CaseDocumentsSection.tsx](../../frontend/src/components/CaseDocumentsSection.tsx), [client.ts](../../frontend/src/api/client.ts), [errors.ts](../../frontend/src/api/errors.ts), [EvidencePanel.tsx](../../frontend/src/components/EvidencePanel.tsx), [MobileEvidenceSheet.tsx](../../frontend/src/components/MobileEvidenceSheet.tsx), [App.tsx](../../frontend/src/App.tsx), and [nginx.conf](../../frontend/nginx.conf) (`client_max_body_size 11m;`).
   - Verified across 32 cases by [verify_v1_3_week12_contract_and_calculator.py](../../scripts/verify_v1_3_week12_contract_and_calculator.py) -> [week12_contract_calculator_verification.json](../../evaluation/results/decision_support/v1_3/week12_contract_calculator_verification.json) and aggregated across all **17/17** `LOCKED` gates by [verify_v1_3_release_summary.py](../../scripts/verify_v1_3_release_summary.py) -> [v1_3_release_summary.json](../../evaluation/results/decision_support/v1_3/v1_3_release_summary.json).

---

## 2. Deployment Profile Policy

| Profile | Upload Endpoint (`/api/v1/cases/{case_id}/documents`) | Case Ownership (`X-Owner-ID`) | Intended Usage |
|---|---|---|---|
| **`local`** | Enabled (`<= 10 MB`, 12-layer security, UUID temp storage, immediate delete cleanup) | Optional single-user local workspace | Local desktop / Docker single-user evaluation |
| **`public`** | **Disabled (`403 PUBLIC_UPLOAD_DISABLED`)** | Required (`403 CASE_OWNERSHIP_FORBIDDEN` if missing/mismatch) | Public preview prior to Week 15 auth, RBAC, and rate limiting |

---

## 3. Independent Human Review, Live E2E & Frozen Holdout Record

- **Independent Human Review Packet:** External independent human review recorded at [v1_3_independent_review_packet.csv](../../evaluation/review/v1_3_independent_review_packet.csv) (`102` rows across Weeks 9–12 signed by `Trần Phú Hào` as `External independent human reviewer (Law student)`: `95 PASS`, `7 CORRECTED` [all 6 originally flagged items + `dstl-005` applied & verified in code/JSONL], `0 NEEDS_DISCUSSION`, `0 REJECTED`; `independent_valid_rows == 102` per [review_policy.py](../../src/vietnamese_labor_law_assistant/evaluation/review_policy.py)), with `frozen_final: true` and bundle `dataset_sha256` (`1d28cc3db95c3281565c3e327e40eb45f0c738ac1d07c7f16715a1ad6567def6`) frozen in [thresholds_registry.json](../decision_support/thresholds_registry.json) and [v1_3_release_summary.json](../../evaluation/results/decision_support/v1_3/v1_3_release_summary.json).
- **Live Stack & Browser E2E Checks:** Verified live on running CPU Docker Compose stack (`http://127.0.0.1:8080/`) across [v2_0_live_docker_e2e_smoke.json](../../evaluation/results/decision_support/v2_0/v2_0_live_docker_e2e_smoke.json) (`5/5` flows PASS including timeline conflict & `.docx`/`.pdf` upload + contract comparison + delete cleanup) and [v2_0_live_browser_e2e.json](../../evaluation/results/decision_support/v2_0/v2_0_live_browser_e2e.json) (`all_passed: true`, Chromium headless Edge). Full HS256 JWT + rate-limit hardening for the `public` deployment profile is delivered in `v2.0` Week 15.
