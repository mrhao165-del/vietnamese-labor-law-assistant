# AGENTS.md

## 1. Project status

The project has completed the Week 6 retrieval engine, Week 7 MCP Legal Retrieval Server, Week 8 MCP Legal Calculator Server, Week 9 finite LangGraph Agent, Week 10 claim-level citation guardrail, Week 11 browser/API/Docker delivery, and Week 12 technical/review remediation. The v1.0.0 portfolio uses the implemented React/Vite/Nginx -> FastAPI/SQLite -> finite LangGraph -> MCP stdio -> guardrail path. Week 8 remains a deterministic Article 20/35 Python rule engine wrapped by two stdio MCP tools; it is not an LLM legal-reasoning system. The selected retrieval configuration remains unchanged (see README).

## 2. Repository architecture

Production code lives only in `src/vietnamese_labor_law_assistant/`, the primary import package. Its bounded areas are `api`, `common`, `ingestion`, `retrieval`, `generation`, `evaluation`, `calculator`, `agent`, `guardrails`, `mcp_servers`, `mcp_clients`, `decision_support`, and `document_analysis`. Through `v1.3` Week 12 (`v1.1` offline-verified; `v1.2` Weeks 5–8 offline `18/18` + live CPU LLM `3/3` gates `PASS` on `gemini-3.1-flash-lite`, `8/8` turns, `p50=15893.099ms`, `p95=49818.454ms`, `max_llm_calls=2` + project-author pre-review `76 PASS / 14 CORRECTED / 10 NEEDS_DISCUSSION` with external independent review pending; `v1.3` Weeks 9–12 offline **17/17** `LOCKED` gates `PASS` across `102/102` draft cases — Week 9 `5/5`, Week 10 `4/4`, Week 11 `6/6`, Week 12 `2/2` — with project-author pre-review recorded in `evaluation/review/v1_3_independent_review_packet.csv` (`82 PASS` / `6 CORRECTED` / `14 NEEDS_DISCUSSION`; external independent human review pending before holdout freeze), and `sqlalchemy`, `alembic`, `pymupdf`, and `python-multipart` authorized in `docs/releases/v1_3_lockfile_manifest.json`), `v2.0` Week 13 Blocker #1 offline **3/3** `LOCKED` gates `PASS` across `20/20` draft cases (`ingestion/{document_registry,provision_registry,versioning}.py` implementing the 5-entity canonical corpus registry + 6-gate `data/staging/` promotion workflow, backward-compatible `llv2_` versioned chunk IDs in `ingestion/identifiers.py` keeping all 682 frozen `v1.0` chunks untouched, `scripts/stage_legal_document_v2.py`, `evaluation/corpus_identity_v2.py`, `docs/architecture/adr_temporal_identity_v2.md`, and `releases.v2_0` pre-registered & locked at `968c96badf2c787d0fa72ff7a1fba5e32fe4ef36` pending Week 16 holdout freeze) and `v2.0` Week 14 Blocker #2 & #3 offline **5/5** `LOCKED` gates `PASS` across `40/40` draft cases (`retrieval/{temporal,source_resolver}.py` + pre-top_k/pre-RRF half-open `[effective_from, effective_to)` Qdrant/BM25S parity in `retrieval/{models,filters,qdrant_store,lexical_text,bm25_store,sparse,dense,hybrid,service}.py` keeping `v1.0` queries untouched when `query_context is None`, `AMBIGUOUS_DOCUMENT` -> `CLARIFICATION_REQUIRED` across `SourceResolver`, `mcp_servers/legal_retrieval`, `mcp_clients/legal_retrieval.py`, and `agent/{service,case_graph}.py`, fail-closed `RULE_VERSION_UNAVAILABLE` SHA-256/window sync in `{calculator,decision_support}/rule_resolver.py`, anti-stale-version mixing across `guardrails/` keeping locked `0.35 / 0.75` thresholds unchanged, `evaluation/temporal_retrieval_v2.py`, and `scripts/verify_v2_0_week14_temporal_retrieval.py`), and `v2.0` Week 15 offline **3/3** `LOCKED` gates `PASS` across `30/30` draft cases with 0 new dependencies (`common/{logging,telemetry}.py` secret/PII redaction + §3.1 `RequestTelemetryEvent` aggregator, `api/db_schema.py` SQLite `WAL`/`NORMAL` + Alembic `0003_conversation_owner_id`, `api/backup_restore.py` online WAL/attachment drill, `api/security.py` stdlib HS256 JWT + strict cross-owner isolation across `ConversationRepository` & `CaseRepository`, `api/rate_limit.py` `429` + bounded async `503` overload shedding, `docs/operations/{backup_restore,index_rebuild_and_checksums,deployment_profiles}.md`, `docs/architecture/mcp_compatibility_spike.md` deferring 2026-07-28 SDK migration to a dedicated post-`v2.0` PR, `evaluation/hardening_v2.py`, `scripts/{summarize_telemetry_logs,backup_restore_drill,load_test_cpu_v2,verify_v2_0_week15_hardening}.py`; Week 16 final holdout evaluation & `v2.0` release freeze remain planned), `calculator` adds controlled deterministic Articles 25 & 26 probation rules (`probation.py` + SHA-256 `validate_rule_provenance()`) and `RuleVersionUnavailableError`/`CalculatorRuleResolver` (`rule_resolver.py`) adapted cleanly by thin 3rd MCP tool `calculate_probation_terms` while keeping Direct-QA `AgentService` (`max_tool_calls == 3`) untouched; `decision_support` owns user-message Case Intake (`intake.py` `GeneratedCaseIntakeResult` with deterministic quote-anchored offset resolution into strict `CaseIntakeResult`), `IssueRegistry`, `MissingFactDetector`, `clarification`, `RefinedIssue`/`EvidenceRequestSkeleton` refinement, `CaseAnalysisPolicy`, deterministic `EvidencePlan` (`evidence_plan.py`), zero-LLM version-ready `DecisionRule` / provenance compatibility / `LegalApplication` (`rules.py`, `provenance.py`, `application.py`, `service.py`), deterministic zero-LLM `build_case_typed_claims` (`narrative.py`), `DecisionOption` (`options.py`), domain-only Controlled What-If comparison (`what_if.py`), pure append-only fact-revision merge/conflict/projection rules (`case_merge.py`, zero DB imports), Legal Timeline / `DatePrecision` calculator gate / temporal conflict detection (`timeline.py`, zero DB/HTTP/LLM imports), and Contract-vs-Law comparison (`contract_comparison.py` with `detect_provenance_conflations` guaranteeing `contract_vs_law_provenance_conflation_count == 0`); `document_analysis/` owns the untrusted user-upload boundary isolated from canonical `ingestion/` per `docs/architecture/adr_document_analysis_boundary.md` (`models.py`, `protocols.py`, `security.py`, `parser_docx.py`, `parser_pdf.py` using `pymupdf` strictly without silent OCR, `provenance.py` mapping into Guardrail v2 `UserDocumentRef`/`DocumentSourceRecord`, `contract_extractor.py`, and zero-PII `DocumentAnalysisService` with `reparse_stored_document`); `guardrails/` adds acyclic Week-7/8 `claim_kinds.py`, `provenance.py` (`ProvenanceRef`), `verifier_registry.py` (6 verifiers wrapping unchanged `CitationGuardrailService` at `0.35 / 0.75`), and `decision_support.py` (`DecisionSupportGuardrailService`); `api/` adds SQLAlchemy 2.0 Core schema + Alembic migrations (`db_schema.py`, `alembic/` `0001`+`0002` with `render_as_batch=True` and `trg_case_fact_revisions_append_only`), `case_models.py`, `case_repository.py`, thin `case_routes.py`, thin `document_routes.py` (`/api/v1/cases/{case_id}/documents` + `/analysis`, fail-closed `403 PUBLIC_UPLOAD_DISABLED` on `public` profile), `LocalAttachmentCleanupHook`, additive `case_id` / multi-turn & document `InputContext` in `POST /api/v1/chat`, and `common/settings.py` `deployment_profile` (`local` vs `public`); `evaluation/{case_memory,case_timeline,case_document_analysis,case_contract_analysis,v1_2_review_packets,v1_3_review_packets}.py` verify offline gates (`16/16`, `24/24`, `30/30`, `32/32`); `agent/case_graph.py` & `agent/case_guardrail_runner.py` forward `documents: Sequence[DocumentSourceRecord]` cleanly alongside `source_texts_by_ref`. `apps/` and `scripts/` are adapters or entrypoints; MCP adapters may only adapt and call core services, never host business logic.

## 3. File placement rules

- Always read `pyproject.toml` and inspect the directory tree before creating a module.
- Before creating code, decide whether it belongs to `api`, `common`, `ingestion`, `retrieval`, `generation`, `evaluation`, `agent`, `guardrails`, `decision_support`, or `document_analysis`.
- Do not create a new top-level directory when an existing location fits.
- Do not put business logic in `apps/`, `scripts/`, or `mcp_servers/`; they may only adapt and call the core package.
- Put future case-analysis domain rules and models in `decision_support/`; keep `agent` limited to finite orchestration over bounded capabilities. Do not put decision-support rules in API routes, MCP clients/servers, scripts, or the existing direct-QA `AgentService`.
- Do not duplicate logic across modules. Avoid generic names such as `helpers.py`, `utils.py`, `misc.py`, or `common.py`; name modules for their concrete responsibility.
- Do not put Python code in `data/`, `docs/`, or `evaluation/results/`.

## 4. Import and naming rules

- Never import from `src`; use absolute imports beginning with `vietnamese_labor_law_assistant`.
- Do not create Python production packages at repository root or rename the primary package/distribution without an explicit architectural decision.
- Keep every `__init__.py` minimal and free of I/O, environment reads, model loading, network clients, print statements, and runtime initialization.

## 5. Testing requirements

- Every new production module needs a corresponding test under the matching `tests/unit/<area>/` path; integration and end-to-end tests belong in their named directories.
- Update imports, tests, README, and architecture documentation whenever structure changes.
- Unit tests must be offline: do not call an LLM API, download a model, or require Internet access.

## Week 9 verification status

`WEEK9_COMPLETE`: the canonical quality gate, real Week 7 MCP runtime, Week 6–8 regressions,
Week 9 targeted tests, and 40-case offline contract evaluation all passed on 2026-07-18. Claim-level
citation verification was subsequently delivered and verified in Week 10; do not replace it with
placeholder behavior.


## 6. Protected files and generated artefacts

- Do not edit or delete source data in `data/raw`, generated data in `data/processed`, evaluation datasets, or official benchmark artefacts in `evaluation/results` unless explicitly requested.
- Do not change the Week 5 configuration `R2_H2_C10_O5_L512_B1`, benchmark schemas, metrics, or reported results without explicit approval.
- Never commit `.env`, API keys, tokens, or sensitive data.

## 7. Definition of done

Changes preserve the `src` layout, have no competing copies of a service, pass the relevant offline checks, and leave protected artefacts untouched. Run the configured formatter, linter, type checker, and appropriate tests where resources permit; report any check not run or failing truthfully.

## 8. Forbidden actions

- Do not implement Guardrail features merely to fill directory scaffolds. The existing `agent/` bounded area may only orchestrate existing MCP clients; do not put retrieval/calculator rules or direct backend access there.
- Do not add retrieval, chunking, metrics, prompts, or business rules to adapters/entrypoints.
- Do not use `git reset --hard`, `git clean -fd`, or overwrite unrelated user changes.
