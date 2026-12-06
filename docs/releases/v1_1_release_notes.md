# Release Notes — `v1.1` (Phase A: Outer Routing, Case Intake, Clarification & Refined Issues)

> **Status:** `CODE_DONE_LIVE_AND_HUMAN_REVIEW_PENDING` (all Week 1–4 code and offline gates are implemented and verified; live LLM evaluation and independent human review of the `v1_1` datasets remain open before freezing holdout evidence).
>
> **Product positioning & corpus scope:** This assistant supports structured legal-information lookup and issue/fact organization over the repository's local Vietnamese Labour Code 2019 snapshot (`labor_law.docx`, 682 clauses / 220 articles, snapshot `2026-07-10`). It is not a law firm, provides no professional legal advice, and `v1.1` deliberately stops at the fail-closed intake/clarification/skeleton stage without issuing substantive legal conclusions or rule recommendations.

---

## 1. What Was Delivered Across Weeks 1–4

1. **Week 1 — Outer Request Routing & Preserved v1.0 Baseline (`IMPLEMENTED`):**
   - Outer `RequestMode` (`DIRECT_QA | CASE_ANALYSIS | OUT_OF_SCOPE`) in `agent/mode_routing.py` and `AssistantService` facade in `agent/assistant_service.py`.
   - Frozen `AgentIntent`, `WorkflowStatus`, `R2_H2_C10_O5_L512_B1` retrieval configuration, `citation_guardrail`, and `220/220` direct article lookup preserved untouched.

2. **Week 2 — One-Stage Structured Case Intake (`CODE_DONE_LIVE_PENDING`):**
   - `decision_support/{enums,issues,models,protocols,intake}.py` enforcing single-call `client.beta.chat.completions.parse`, strict Unicode code-point `SourceSpan` validation, and separation of `assertion_mode` (`EXPLICIT`/`INFERRED`) from `verification_status=UNVERIFIED`.
   - `evaluation/case_intake.py` and `data/evaluation/decision_support/v1_1/case_intake_dev.jsonl` (10 dev records).

3. **Week 3 — Issue-Driven Missing Facts & Bounded Clarification (`IMPLEMENTED` offline):**
   - `decision_support/issue_registry.py` verified against canonical chunks (`ll_d0c5f537983c0aad635529f412e426f5`, `ll_6af59ba448952c1c927978713d34d984`, `ll_610e9077fc973dabc980978eb3f3da54`, `ll_637097a07e629f3154a38864853c6790`).
   - Pure deterministic `detect_missing_facts` (`missing_facts.py`), bounded non-conclusive Vietnamese `build_clarification_plan` (`clarification.py`), and `evaluation/case_missing_facts.py`.
   - Pre-registered thresholds in [thresholds_registry.json](../decision_support/thresholds_registry.json) locked (`LOCKED`) prior to holdout runs.

4. **Week 4 — Refined Issues, Finite `CaseGraph` v1.1, Additive API & Frontend (`CODE_DONE_LIVE_PENDING`):**
   - `RefinedIssueStatus` (`ACTIVE | POSSIBLE | RESOLVED_OUT | UNSUPPORTED_SCOPE`), `EvidenceRequestSkeleton` (`decision_support/issues.py`), and deterministic `decision_support/issue_refinement.py` (blocking critical gaps, rejecting `INFERRED`/conflicting bypasses, and preventing premature conclusions).
   - Finite acyclic LangGraph workflow in `agent/case_graph.py` wired cleanly through `AssistantService` and `api/dependencies.py` (while keeping parameterless `CaseGraph()` fail-closed as `CASE_ANALYSIS_NOT_READY`).
   - Backward-compatible additive fields `request_mode` and `case_summary` in `api/chat_models.py`, `api/public_mapper.py`, and `api/main.py` with multi-turn `previously_asked_fact_keys` deduplication from trailing clarification turns.
   - Frontend [types.ts](../../frontend/src/api/types.ts), [client.ts](../../frontend/src/api/client.ts), [MessageBubble.tsx](../../frontend/src/components/MessageBubble.tsx), [EvidencePanel.tsx](../../frontend/src/components/EvidencePanel.tsx), [MobileEvidenceSheet.tsx](../../frontend/src/components/MobileEvidenceSheet.tsx), [TopBar.tsx](../../frontend/src/components/TopBar.tsx), and [App.tsx](../../frontend/src/App.tsx): automatic Mode badge (*Tra cứu điều luật / Phân tích tình huống / Ngoài phạm vi*), `Tình huống` panel showing unverified facts and missing fields, `'CASE_ANALYSIS'` added to `Route`, HTTP timeout synced to `300_000` ms with slow CPU notice, and offline frontend tests via `npm test` (`node --test` + `esbuild`) preserving `frontend/package-lock.json` exact bytes.
   - Evaluator `evaluation/case_refined_issues.py`, deterministic verifier [verify_v1_1_case_workflow.py](../../scripts/verify_v1_1_case_workflow.py), unfrozen draft holdout dataset + CSV review packet (project-author AI-assisted pre-review recorded; independent review still pending) under [data/evaluation/decision_support/v1_1/](../../data/evaluation/decision_support/v1_1/), and offline report [offline_workflow_verification.json](../../evaluation/results/decision_support/v1_1/offline_workflow_verification.json).

---

## 2. Verification Status & Open Gates Before Holdout Freeze

- **Verified offline:** Deterministic missing-fact & refined-issue suites (`critical_fact_leakage == 0`, `premature_conclusion_rate == 0.0`, `missing_fact_precision == 1.0`, `missing_fact_recall == 1.0`, `duplicate_question_rate == 0.0`, `max_questions_per_round_compliance == 1.0`, `refined_issue_macro_f1 == 1.0`, `refined_issue_critical_recall == 1.0` on deterministic fixture set `case_workflow_eval_v1_1.jsonl`), `validate_frozen_evidence_bytes.py`, `validate_week12_release.py`, `verify_week9_agent.py`, `verify_week10_guardrail.py`, and frontend `typecheck`/`lint`/`test`/`build`/`npm audit`.
- **Open items (`NOT_RUN` / `PENDING_HUMAN_REVIEW`):**
  1. Independent human review of all labels in `case_intake_dev.jsonl` and [case_intake_holdout_draft.jsonl](../../data/evaluation/decision_support/v1_1/case_intake_holdout_draft.jsonl) via [case_intake_holdout_review_packet.csv](../../data/evaluation/decision_support/v1_1/case_intake_holdout_review_packet.csv).
  2. Live LLM evaluation runs (`scripts/run_case_intake_evaluation.py --live` and holdout run) and recording frozen `dataset_sha256` into [thresholds_registry.json](../decision_support/thresholds_registry.json) after holdout freeze.
  3. Live browser end-to-end smoke run against running API/Docker stack (if deploying with live LLM credentials).
