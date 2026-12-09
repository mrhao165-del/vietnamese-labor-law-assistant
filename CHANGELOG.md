# Changelog

All notable changes to this portfolio project are documented in this file.

## [2.0.0] - 2026-12-09

### Added
- **Legal Corpus Identity v2 (Week 13):** Backward-compatible `llp_`, `llpv_`, and `llv2_` versioned identifiers (`ingestion/identifiers.py`), 5-entity canonical registries (`document_registry.py`, `provision_registry.py`), and 6-gate `data/staging/` review & promotion workflow (`versioning.py`, `scripts/stage_legal_document_v2.py`) preserving all 682 frozen `v1.0` chunks.
- **Temporal Retrieval, `SourceResolver` & `RuleResolver` (Week 14):** Pre-`top_k`/pre-RRF half-open `[effective_from, effective_to)` and non-`DRAFT` filtering across Qdrant & BM25S (`retrieval/temporal.py`), `SourceResolver` disambiguation (`AMBIGUOUS_DOCUMENT -> CLARIFICATION_REQUIRED`), fail-closed `RuleResolver` synchronization (`{calculator,decision_support}/rule_resolver.py`), and anti-stale-version Guardrail v2 gates.
- **Production Hardening & MCP Compatibility Spike (Week 15):** Secret/PII-redacted structlog telemetry (`common/{logging,telemetry}.py`, `scripts/summarize_telemetry_logs.py`), SQLite `WAL` + Alembic `0003_conversation_owner_id`, online SQLite backup/restore drill (`api/backup_restore.py`, `scripts/backup_restore_drill.py`), stdlib HS256 Bearer JWT & strict `owner_id` isolation (`api/security.py`), sliding-window `429` & async concurrency `503` overload shedding (`api/rate_limit.py`), operational runbooks (`docs/operations/`), separate MCP Spec 2026-07-28 spike (`docs/architecture/mcp_compatibility_spike.md`), and CPU load harness (`scripts/load_test_cpu_v2.py`).
- **Release `v2.0.0` Verification, Independent Review & Freeze (Week 16):** 36-case adversarial security suite (`evaluation/security_and_release_v2.py`), external independent human review (`Trần Phú Hào`) recorded across `v1.1–v2.0` (`116 PASS / 10 CORRECTED / 0 NEEDS_DISCUSSION` on `126` `v2.0` rows), live CPU Docker Compose `5/5` E2E + headless Chromium browser E2E (`all_passed: true`), and `dataset_sha256` holdout freezes (`thresholds_registry.json`).
- **GitHub Portfolio Cleanup & Diagrams:** Updated `README.md` with GitHub-native Mermaid architecture/workflow/guardrail diagrams, accurate `v2.0.0` documentation, and removed unreferenced historical draft week documents on `main` while preserving all frozen/CI-verified artefacts.

## [1.3.0] - Phase C (Weeks 9–12)

### Added
- Persistent append-only Case Memory via SQLAlchemy 2.0 Core + Alembic (`0001`, `0002` + `trg_case_fact_revisions_append_only`) and pure domain merge/conflict resolution (`decision_support/case_merge.py`).
- Deterministic Legal Timeline, 5-level `DatePrecision` calculator date gate, and temporal conflict alerts (`decision_support/timeline.py`, `LegalTimelineSection.tsx`).
- Isolated untrusted `document_analysis/` boundary for `.docx` and text-`.pdf` (`pymupdf`, zero silent OCR -> `NEEDS_OCR`, 12-layer upload defense, prompt-injection fencing) + fail-closed `403 PUBLIC_UPLOAD_DISABLED` on `public` profile.
- Controlled Articles 25 & 26 Probation Calculator (`calculator/probation.py`, `calculate_probation_terms` MCP tool) and Contract-vs-Law comparison (`decision_support/contract_comparison.py`, `0` provenance conflations).

### Verified
- **17/17** `LOCKED` `v1.3` gates passed offline across `102/102` frozen cases (`95 PASS / 7 CORRECTED` independent review).

## [1.2.0] - Phase B (Weeks 5–8)

### Added
- Deterministic `EvidencePlan`, `CaseAnalysisPolicy`, and MCP session batching (`execute_batch()`).
- Zero-LLM version-ready `DecisionRule` engine (16 active Article 20/35 rules) with SHA-256 provenance.
- Guardrail v2 (`ClaimVerifierRegistry` + `ProvenanceRef`) wrapping `CitationGuardrailService` (`0.35 / 0.75`).
- Conditional `DecisionOption`s (`options.py`), domain-only Controlled What-If (`what_if.py`), quote-anchored `GeneratedCaseIntakeResult`, and 6-section `v1.2` React panels with fixed disclaimer.

### Verified
- **18/18** offline gates + **3/3** live CPU LLM gates (`gemini-3.1-flash-lite`, `8/8` turns, `p50=15893.099 ms`, `p95=49818.454 ms`, `max_llm_calls=2`) and `100`-row independent review (`86 PASS / 14 CORRECTED`).

## [1.1.0] - Phase A (Weeks 1–4)

### Added
- Outer `AssistantService` + `RequestMode` (`DIRECT_QA | CASE_ANALYSIS | OUT_OF_SCOPE`) preserving frozen `v1.0` `AgentService`.
- Structured Case Intake, `IssueRegistry`, missing-fact detection, bounded clarification, `RefinedIssue`, and finite `CaseGraph`.

### Verified
- Live `gemini-3.1-flash-lite` intake passed issue F1 (`0.9545 >= 0.88`) and recall (`1.0 >= 0.95`); strict normalized-tuple extraction (`0.4444` holdout) documented candidly alongside frozen dev/holdout independent reviews.

## [1.0.0] - Initial Portfolio Release

### Added
- Canonical Bộ luật Lao động 2019 snapshot (`682` chunks / `220` articles), locked hybrid retrieval + reranking (`R2_H2_C10_O5_L512_B1`), Articles 20/35 calculator, finite Direct-QA LangGraph + MCP `stdio` tools, citation/semantic guardrail (`0.35 / 0.75`), React/Vite/Nginx/FastAPI/SQLite CPU Docker Compose stack, reproducible PNG/Mermaid portfolio assets, and GitHub Actions CI.
