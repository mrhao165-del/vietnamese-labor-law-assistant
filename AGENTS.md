# AGENTS.md

## 1. Project status

The project has completed the Week 6 retrieval engine, Week 7 MCP Legal Retrieval Server, Week 8 MCP Legal Calculator Server, Week 9 finite LangGraph Agent, Week 10 claim-level citation guardrail, Week 11 browser/API/Docker delivery, and Week 12 technical/review remediation. The v1.0.0 portfolio uses the implemented React/Vite/Nginx -> FastAPI/SQLite -> finite LangGraph -> MCP stdio -> guardrail path. Week 8 remains a deterministic Article 20/35 Python rule engine wrapped by two stdio MCP tools; it is not an LLM legal-reasoning system. The selected retrieval configuration remains unchanged (see README).

## 2. Repository architecture

Production code lives only in `src/vietnamese_labor_law_assistant/`, the primary import package. Its bounded areas are `api`, `common`, `ingestion`, `retrieval`, `generation`, `evaluation`, `calculator`, `agent`, `guardrails`, `mcp_servers`, `mcp_clients`, `decision_support`, and `document_analysis`. Through `v1.3` Week 11 (`v1.1` offline-verified; `v1.2` Weeks 5–8 offline `18/18` + live CPU LLM `3/3` gates `PASS` on `gemini-3.1-flash-lite`, `8/8` turns, `p50=15893.099ms`, `p95=49818.454ms`, `max_llm_calls=2` + project-author pre-review `76 PASS / 14 CORRECTED / 10 NEEDS_DISCUSSION` with external independent review pending; `v1.3` Week 9 offline `5/5` LOCKED gates `PASS` + Week 10 offline `4/4` LOCKED gates `PASS` + Week 11 offline `6/6` LOCKED gates `PASS` on `30/30` draft cases with `sqlalchemy`, `alembic`, `pymupdf`, and `python-multipart` authorized in `docs/releases/v1_3_lockfile_manifest.json`), `decision_support` owns user-message Case Intake (`intake.py` `GeneratedCaseIntakeResult` with deterministic quote-anchored offset resolution into strict `CaseIntakeResult`), `IssueRegistry`, `MissingFactDetector`, `clarification`, `RefinedIssue`/`EvidenceRequestSkeleton` refinement, `CaseAnalysisPolicy`, deterministic `EvidencePlan` (`evidence_plan.py`), zero-LLM version-ready `DecisionRule` / provenance compatibility / `LegalApplication` (`rules.py`, `provenance.py`, `application.py`, `service.py`), deterministic zero-LLM `build_case_typed_claims` (`narrative.py`), `DecisionOption` (`options.py`), domain-only Controlled What-If comparison (`what_if.py`), pure append-only fact-revision merge/conflict/projection rules (`case_merge.py`, zero DB imports), and Week-10 Legal Timeline / `DatePrecision` calculator gate / temporal conflict detection (`timeline.py`, zero DB/HTTP/LLM imports); `document_analysis/` owns the untrusted user-upload boundary isolated from canonical `ingestion/` per `docs/architecture/adr_document_analysis_boundary.md` (`models.py`, `protocols.py`, `security.py`, `parser_docx.py`, `parser_pdf.py` using `pymupdf` strictly without silent OCR, `provenance.py` mapping into Guardrail v2 `UserDocumentRef`/`DocumentSourceRecord`, and zero-PII `DocumentAnalysisService`); `guardrails/` adds acyclic Week-7/8 `claim_kinds.py`, `provenance.py` (`ProvenanceRef`), `verifier_registry.py` (6 verifiers wrapping unchanged `CitationGuardrailService` at `0.35 / 0.75`), and `decision_support.py` (`DecisionSupportGuardrailService`); `api/` adds SQLAlchemy 2.0 Core schema + Alembic migrations (`db_schema.py`, `alembic/` `0001`+`0002` with `render_as_batch=True` and `trg_case_fact_revisions_append_only`), `case_models.py`, `case_repository.py` (`sync_case_events`, `get_case_timeline`, `get_document`, `delete_document`, `purge_expired_documents`), thin `case_routes.py` (`GET /api/v1/cases/{case_id}/timeline`), thin `document_routes.py` (`/api/v1/cases/{case_id}/documents` fail-closed `403 PUBLIC_UPLOAD_DISABLED` on `public` profile), `LocalAttachmentCleanupHook`, additive optional `case_id` / multi-turn resume in `POST /api/v1/chat` & `CaseSummaryResponse.{timeline_events, temporal_conflicts}`, and `common/settings.py` `deployment_profile` (`local` vs `public` ownership guard) + `document_*` bounds per `docs/architecture/adr_persistence_case_memory.md` and `docs/architecture/adr_document_analysis_boundary.md`; `evaluation/{case_memory,case_timeline,case_document_analysis,v1_2_review_packets}.py` verify offline Case Memory (`16/16`), Legal Timeline (`24/24`), Secure Document Analysis (`30/30`), and preserve review packets; `agent/case_graph.py` orchestrates finitely with `CaseTimeline` extraction, optional `CaseEvidenceRunner`, `CaseRuleRunner`, `CaseGuardrailRunner` (`agent/case_guardrail_runner.py` preserving per-ref `source_texts_by_ref`), and optional multi-turn `prior_facts` / `prior_candidate_issues` / `source_texts_by_ref`, while `api/dependencies.py:get_assistant_service()` wires `CaseEvidenceExecutor`, `BundleCaseRuleRunner`, and `BundleCaseGuardrailRunner` (`docs/architecture/adr_guardrail_v2_provenance.md`), leaving parameterless `CaseGraph()` fail-closed as `CASE_ANALYSIS_NOT_READY`. `apps/` and `scripts/` are adapters or entrypoints; MCP adapters may only adapt and call core services, never host business logic.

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
