# Repository structure

## Why this project uses a `src` layout

The installable code is isolated under `src/`, so imports exercised in tests and deployments resolve the installed package rather than accidentally resolving files from the repository root. This prevents a root-level module from shadowing production code and makes the package boundary explicit.

`vietnamese_labor_law_assistant` is the sole production import package. Production code imports it with absolute paths such as `from vietnamese_labor_law_assistant.retrieval.hybrid import HybridRetriever`. Imports beginning with `src` are prohibited.

## Directory responsibilities

| Path | Responsibility |
| --- | --- |
| `src/vietnamese_labor_law_assistant/api/` | FastAPI factory, routes, HTTP schemas, dependency wiring, Week 15 `backup_restore.py`, `security.py`, `rate_limit.py`, and SQLite `WAL` / Alembic `0003` ownership persistence. |
| `src/vietnamese_labor_law_assistant/common/` | Configuration (`deployment_profile` & public JWT/rate-limit bounds), secret/PII-redacted structlog (`logging.py`), and sanitized telemetry contracts (`telemetry.py`). |
| `src/vietnamese_labor_law_assistant/ingestion/` | DOCX parsing, normalization, chunking, identifiers (`ll_` v1.0 & `llv2_` versioned Identity v2), 5-entity canonical registries (`document_registry.py`, `provision_registry.py`, `versioning.py`), staging promotion workflow, writers, and validation. |
| `src/vietnamese_labor_law_assistant/retrieval/` | Embedding, Qdrant, BM25S, tokenization, RRF, hybrid retrieval, reranking, Week 14 `temporal.py` (`LegalQueryContext`), and `source_resolver.py`. |
| `src/vietnamese_labor_law_assistant/generation/` | Prompts, LLM adapter, answer contracts, citations, and RAG orchestration. |
| `src/vietnamese_labor_law_assistant/evaluation/` | Reusable evaluation contracts, datasets, metrics, and runners across `v1.0–v2.0` (`corpus_identity_v2.py`, `temporal_retrieval_v2.py`, `hardening_v2.py`, `security_and_release_v2.py`, `v2_0_review_packets.py`). |
| `src/vietnamese_labor_law_assistant/calculator/` | Pure deterministic legal rule registry (Articles 20, 25, 26, 35), calculator models, date/probation arithmetic, SHA-256 source-provenance validation, and Week 14 `rule_resolver.py`. |
| `src/vietnamese_labor_law_assistant/mcp_servers/` | MCP transport/tool adapters that call existing core services only. |
| `src/vietnamese_labor_law_assistant/mcp_clients/` | Reusable protocol clients for project-owned MCP servers. |
| `src/vietnamese_labor_law_assistant/agent/` | Finite LangGraph orchestration, policies, typed state, safe errors, traces, and MCP client gateways. |
| `src/vietnamese_labor_law_assistant/guardrails/` | Week 10 typed citations, canonical source registry, grounding, optional structured judge, aggregation, Week 7/14 Guardrail v2 anti-stale-version mixing, and fail-closed policy. |
| `src/vietnamese_labor_law_assistant/decision_support/` | Week 2–12 case-intake vocabulary, issue registry, missing-fact/clarification/refinement contracts, `CaseAnalysisPolicy`, deterministic `EvidencePlan`, zero-LLM version-ready `DecisionRule` / provenance / application core, zero-LLM `narrative.py`, conditional `DecisionOption` builder (`options.py`), domain-only Controlled What-If comparison (`what_if.py`), append-only Case Memory merge rules (`case_merge.py`), Legal Timeline / `DatePrecision` calculator date gate (`timeline.py`), and Contract-vs-Law comparison with zero provenance conflation (`contract_comparison.py`). |
| `src/vietnamese_labor_law_assistant/document_analysis/` | Week 11–12 untrusted upload boundary isolated from `ingestion/` (`models.py`, `protocols.py`, 12-layer upload defense & prompt-injection fencing `security.py`, `parser_docx.py`, `parser_pdf.py` via `pymupdf` with zero silent OCR, `provenance.py` -> `UserDocumentRef`, `contract_extractor.py`, and zero-PII `DocumentAnalysisService`). |
| `apps/` | Historical adapter convention; this directory is not present in the current tree. The implemented frontend is `frontend/`. |
| `scripts/` | Thin operational CLIs: parse arguments, invoke the package, write artefacts, return an exit code. |
| `tests/` | Tests mirroring production areas: `unit`, `integration`, and `end_to_end`. |
| `data/` | Source data, processed artefacts, and evaluation datasets; never Python code. |
| `evaluation/results/` | Benchmark outputs only; never production logic. |
| `docs/` | Human documentation only; never Python code. |

Empty roadmap directories are intentionally not versioned. The Week 9 `agent/` directory exists because it contains the production LangGraph implementation; it imports only MCP clients, generation protocols, and common settings/logging, never retrieval or calculator core services.

## Adding a module

1. Read `pyproject.toml`, this guide, and the current tree.
2. Choose the owning bounded area before writing code.
3. Add the production module below `src/vietnamese_labor_law_assistant/<area>/` and a mirrored unit test below `tests/unit/<area>/`.
4. Use absolute imports from `vietnamese_labor_law_assistant` and keep `__init__.py` inert.
5. If the module changes the visible architecture, update this document and the README.

Correct placement:

```text
src/vietnamese_labor_law_assistant/retrieval/query_expansion.py
tests/unit/retrieval/test_query_expansion.py
scripts/rebuild_lexical_index.py              # thin CLI calling retrieval code
```

Incorrect placement:

```text
apps/frontend/retrieval.py                    # core logic in an application adapter
mcp_servers/legal_retrieval/hybrid.py         # duplicated retrieval algorithm
data/parse_law.py                             # executable code in data
src/retrieval/hybrid.py                       # breaks the primary package boundary
```

## Dependency direction

```text
adapters: apps / scripts / mcp_servers / mcp_clients
                  |
                  v
api -> generation -> retrieval -> ingestion
 |         |            |
 v         v            v
common   evaluation    common
```

`api` is an HTTP adapter and wires services; it must not duplicate retrieval or generation algorithms. `generation` may consume retrieval contracts. `retrieval` may consume ingestion data contracts. `evaluation` may use package contracts and metrics, but benchmark artefacts remain outside the package. `common` stays small and cannot become a catch-all dependency sink.

## v1.1–v1.3 decision-support & Case Memory boundary (Weeks 1–12 as built)

The frozen v1.0 direct path remains `AgentService -> finite LangGraph -> existing MCP capabilities
-> guardrail`. The chat API uses the v1.1 additive outer `AssistantService` and `RequestMode`:
`DIRECT_QA` delegates unchanged to the existing `AgentService`; `OUT_OF_SCOPE` terminates safely;
`CASE_ANALYSIS` runs the finite acyclic `CaseGraph` (`normalize_input -> case_intake ->
detect_missing_facts -> {build_clarification | refine_issues -> evidence_request_skeleton ->
optional execute_evidence_plan -> optional apply_case_rules -> optional verify_case_claims}`), while
parameterless `CaseGraph()` still fails closed as `CASE_ANALYSIS_NOT_READY`. The `calculator/` domain adds pure Articles 25 & 26 probation rules (`probation.py`) exposed over the thin `calculate_probation_terms` stdio MCP tool without changing `DIRECT_QA`. The `decision_support` bounded domain capability contains Case Intake (`enums.py`, `models.py`, `protocols.py`, `intake.py` with provider-facing `GeneratedCaseIntakeResult` + deterministic quote-anchored Unicode offset resolution), `issue_registry.py`, `missing_facts.py`, `clarification.py`, `issues.py` (`RefinedIssue`, `EvidenceRequestSkeleton`), `issue_refinement.py`, `policies.py` (`CaseAnalysisPolicy`), `evidence_plan.py`, Week-6 deterministic rule engine (`rules.py`, `provenance.py`, `application.py`, `service.py`), zero-LLM claim builder (`narrative.py`), Week-8 conditional option builder (`options.py`), domain-only Controlled What-If comparison (`what_if.py`, no dedicated HTTP endpoint), pure append-only Case Memory merge/conflict/projection rules (`case_merge.py`, zero SQLAlchemy/SQLite imports), Week-10 Legal Timeline / `DatePrecision` calculator gate / temporal conflict detection (`timeline.py`, zero DB/HTTP/LLM imports, integrated into `missing_facts.py` & `evidence_plan.py`), and Week-12 Contract-vs-Law comparison (`contract_comparison.py` with `detect_provenance_conflations`). `document_analysis/` establishes the isolated untrusted user-upload boundary (`models.py`, `protocols.py`, `security.py`, `parser_docx.py`, `parser_pdf.py` via `pymupdf` without silent OCR, `provenance.py`, `contract_extractor.py`, `service.py`) forbidden from importing `ingestion/` and vice versa. `guardrails/` adds acyclic Week-7/8 Guardrail v2 (`claim_kinds.py`, `provenance.py`, `verifier_registry.py`, `decision_support.py`) wrapping the untouched Week-10 `CitationGuardrailService` (`0.35 / 0.75`). Starting in Week 9–12 (`v1.3`), SQLAlchemy 2.0 Core + Alembic migrations (`alembic/`, `api/db_schema.py`), `api/case_models.py`, `api/case_repository.py`, `api/case_routes.py`, and `api/document_routes.py` (`/api/v1/cases/{case_id}/documents` + `/analysis`, fail-closed `403 PUBLIC_UPLOAD_DISABLED` on `public` profile) upgrade both legacy `v1.0` SQLite databases and fresh databases (`0001_baseline_v1_0_conversations -> 0002_case_memory_tables`), enforce `trg_case_fact_revisions_append_only`, support multi-conversation `case_id` + document `InputContext` resume across restarts (paired with per-reference `source_texts_by_ref` and `documents` isolation in `agent/case_guardrail_runner.py`), and provide `ON DELETE CASCADE` + `LocalAttachmentCleanupHook` + `deployment_profile` (`local`/`public`) ownership guards (`docs/releases/v1_3_lockfile_manifest.json` authorizes `uv.lock` supersession for `sqlalchemy`, `alembic`, `pymupdf`, and `python-multipart` while keeping historical `v1.0` manifests untouched). `evaluation/` includes `case_{intake,missing_facts,refined_issues,evidence_plan,decision_rules,guardrail_v2,options_whatif,memory,timeline,document_analysis,contract_analysis}.py` and `v1_{2,3}_review_packets.py` (orchestrated with `scripts/verify_v1_3_week9_case_memory.py`, `scripts/verify_v1_3_week10_timeline.py`, `scripts/verify_v1_3_week11_documents.py`, `scripts/verify_v1_3_week12_contract_and_calculator.py`, `scripts/verify_v1_3_release_summary.py`, and `scripts/export_v1_3_review_packet.py`). `agent/case_evidence_executor.py` and `agent/case_guardrail_runner.py` are wired at runtime in `api/dependencies.py:get_assistant_service()`. `api/` maps additive optional `request_mode`, `case_id`, and `case_summary` fields (`timeline_events`, `temporal_conflicts`, `attached_documents`, `contract_comparisons`) rendered by `frontend/src/components/{CaseAnalysisSections,LegalTimelineSection,CaseDocumentsSection}.tsx` with zero-leakage filtering by released claims without changing any v1.0 `DIRECT_QA` contract; Weeks 13–16 implement `v2.0` Blockers #1–#3 (corpus identity, temporal retrieval/source resolution, rule sync), production hardening/telemetry/public security/MCP spike, adversarial security suite, cross-release regression aggregation, and `v2.0` release packaging (`RELEASE_READY_FROZEN`), while additional MCP servers remain excluded from this scope.

`AgentIntent` remains a direct-QA tool-plan contract and `WorkflowStatus` remains an execution
status; `CLARIFICATION_REQUIRED` is not a request mode. No decision-support MCP server is planned
in this scope. See [the boundary ADR](adr_decision_support_boundary.md),
[the Guardrail v2 provenance ADR](adr_guardrail_v2_provenance.md),
[the Persistence & Case Memory ADR](adr_persistence_case_memory.md),
[the Document Analysis boundary ADR](adr_document_analysis_boundary.md), and
[the Temporal Corpus Identity v2 ADR](adr_temporal_identity_v2.md) for the complete dependency
and fail-closed contracts.

### v2.0 Legal Corpus Identity v2 (Week 13 as built)

Week 13 (`v2.0` Blocker #1) extends `ingestion/` without touching the frozen `v1.0` snapshot (`data/processed/labor_law_clauses.jsonl`, 682 `ll_*` chunks): `identifiers.py` adds deterministic `llp_*` (`build_provision_id`), `llpv_*` (`build_provision_version_id`), and `llv2_*` (`build_versioned_chunk_id`) identifiers alongside unchanged `build_chunk_id`; `document_registry.py` and `provision_registry.py` store the 5 canonical entities (`LegalDocument`, `LegalDocumentVersion`, `LegalProvision`, `LegalProvisionVersion`, `VersionedLegalChunk`) and fail-closed `is_current_law_resolution_eligible()`; and `versioning.py` implements the 6-gate `data/staging/` validation, human CSV review check, rule checksum impact report (via dependency-inverted `RuleChecksumBinding`), canonical promotion, and `v1.0` snapshot bootstrap (`scripts/stage_legal_document_v2.py`), verified offline by `evaluation/corpus_identity_v2.py` across 20 cases (**3/3** `LOCKED` gates PASS). `ingestion/` remains prohibited from importing `retrieval/`, `calculator/`, `decision_support/`, `evaluation/`, `api/`, `agent/`, or `document_analysis/`.

### v2.0 Temporal Retrieval, SourceResolver & RuleResolver (Week 14 as built)

Week 14 (`v2.0` Blocker #2 & #3) implements temporal retrieval parity, source disambiguation, fail-closed rule-source version synchronization, and guardrail anti-stale-version mixing without mutating the `v1.0` 682-chunk snapshot or `R2_H2_C10_O5_L512_B1` index: `retrieval/temporal.py` (`LegalQueryContext`, `TemporalIndexedChunk`, half-open `[effective_from, effective_to)` & non-`DRAFT` pre-filtering shared identically across `QdrantStore` payload range filters and `Bm25Store`/`SparseRetriever`/`DenseRetriever`/`HybridRetriever`), `retrieval/source_resolver.py` (`SourceResolver` resolving explicit ID/version, Vietnamese document numbers/aliases, partial-amendment ancestors, unique coordinates, and `AMBIGUOUS_DOCUMENT` errors), `calculator/rule_resolver.py` & `decision_support/rule_resolver.py` (`RULE_VERSION_UNAVAILABLE` fail-closed on SHA-256 drift or out-of-window provisions, with zero imports from `retrieval/` or `ingestion/`), `guardrails/` (`DRAFT_VERSION_REJECTED`, `VERSION_NOT_EFFECTIVE_AT_DATE`, `STALE_VERSION_MIXING`, `superseded_effective_mixing_released == 0`), and `AMBIGUOUS_DOCUMENT -> CLARIFICATION_REQUIRED` wiring across `mcp_servers/legal_retrieval`, `mcp_clients/legal_retrieval.py`, and `agent/{service,case_graph}.py`. Verified offline by `evaluation/temporal_retrieval_v2.py` and `scripts/verify_v2_0_week14_temporal_retrieval.py` across `40/40` draft cases (**5/5** `LOCKED` gates PASS).

### v2.0 Production Hardening, Observability, Public Security & MCP Spike (Week 15 as built)

Week 15 adds production hardening without introducing external services or new dependencies: `common/logging.py` (`sanitize_log_event`, `is_sensitive_log_key`, `hash_text_sha256`) and `common/telemetry.py` (`RequestTelemetryEvent`, `detect_telemetry_pii_or_secret_leaks`, `summarize_telemetry_jsonl`, CLI `scripts/summarize_telemetry_logs.py`); SQLite `WAL` + `synchronous=NORMAL` and Alembic `0003_conversation_owner_id` (`api/db_schema.py`, `alembic/versions/0003_conversation_owner_id.py`) paired with online WAL/attachment backup/restore verification (`api/backup_restore.py`, `scripts/backup_restore_drill.py`); stdlib HS256 Bearer JWT authentication (`api/security.py`), strict cross-owner isolation across `ConversationRepository` & `CaseRepository`, sliding-window rate limiting (`429`) and loop-safe `AsyncConcurrencyGuard` overload shedding (`503`) (`api/rate_limit.py`, `api/{main,case_routes,document_routes}.py`); operational runbooks (`docs/operations/{backup_restore,index_rebuild_and_checksums,deployment_profiles}.md`) and separate [MCP Spec 2026-07-28 compatibility spike](mcp_compatibility_spike.md) (deferring SDK migration post-`v2.0`). Verified offline by `evaluation/hardening_v2.py`, `scripts/load_test_cpu_v2.py`, and `scripts/verify_v2_0_week15_hardening.py` across `30/30` draft cases (**3/3** `LOCKED` gates PASS).

### v2.0 Full Evaluation, Adversarial Security & Release Manifest (Week 16 as built)

Week 16 verifies the 36-case adversarial security suite (`data/evaluation/decision_support/v2_0/security/week16_adversarial_security_cases.jsonl`, `evaluation/security_and_release_v2.py`, `scripts/verify_v2_0_week16_security_and_release.py`) covering direct/indirect prompt injection, fake `SYSTEM:`/role escape, citation spoofing, hostile uploads, path traversal, stale-version mixing, and frozen evidence non-waiver (**2/2** `LOCKED` gates PASS), records external independent human review by `Trần Phú Hào` across the 126-row worksheet (`evaluation/v2_0_review_packets.py`, `scripts/export_v2_0_review_packet.py`, `evaluation/review/v2_0_independent_review_packet.csv`: `116 PASS` / `10 CORRECTED` [all applied & verified] / `0 NEEDS_DISCUSSION`; `independent_valid_rows=126`), and aggregates all **13/13** `LOCKED` `v2.0` gates (`126/126` draft cases) alongside latency/checksum inventories and release artefacts ([v2_0_release_checklist.md](../releases/v2_0_release_checklist.md), [v2_0_manifest.json](../releases/v2_0_manifest.json), [v2_0_release_notes.md](../releases/v2_0_release_notes.md)) via `scripts/verify_v2_0_release_summary.py`, with live Docker HTTP (`5/5`), real Chromium browser E2E (`all_passed: true`), and post-E2E `v1.1–v2.0` `dataset_sha256` holdout freeze (`frozen_final: true`) completed.

## Structural audit, 2026-07-14 (historical record)

This section preserves the repository state and roadmap terminology from the audit date. It is not a
description of the final v1.0.0 runtime: the current as-built path is documented in the README and
`docs/architecture/design_evolution.md`.

| Current path | Actual role | Correct layer | Action | Reason and impact |
| --- | --- | --- | --- | --- |
| `src/vietnamese_labor_law_assistant/**` | Reusable production code | `src` primary package | Keep | Already follows the required package and absolute-import model; no imports need relocation. |
| `src/vietnamese_labor_law_assistant/__init__.py` | Placeholder console function | Package metadata | Simplify | Removed `main()` and its print side effect. The unused `project.scripts` entry was removed with it. |
| `apps/api`, `apps/frontend` | Empty scaffold | Future adapters | Remove empty scaffold | FastAPI already lives in `src/.../api`; no duplicate API or references exist. |
| `src/.../mcp_servers/legal_retrieval` | Week 7 stdio MCP server and tool schemas | Adapter | Keep | Adapts the shared `LegalRetriever` and fixed metadata provider; it contains no retrieval algorithm. |
| `src/.../mcp_clients/legal_retrieval.py` | Week 7 stdio protocol client | Adapter | Keep | Starts the MCP server as a subprocess and uses the official MCP client session. |
| `src/.../agent`, `src/.../guardrails` | `__init__.py`-only scaffold | Future production areas | Remove placeholder files | Roadmap items are unimplemented; empty package files would falsely imply functionality. |
| `scripts/` | Operational CLIs and benchmarks | Entry points | Keep | Scripts use package imports; no production module is duplicated. |
| `data/`, `docs/`, `evaluation/results/` | Data, documentation, benchmark artefacts | Non-code storage | Keep protected | No source or Week 3–5 artefacts are moved, deleted, or altered. |

No files were moved or renamed: the audit found no competing implementation and the repository's Git index contains no tracked source files, so `git mv` was not applicable.

## Week 10 structure and boundaries

```text
src/vietnamese_labor_law_assistant/
|-- guardrails/
|   |-- citation_parser.py     # Vietnamese Article/Clause/Point syntax
|   |-- source_registry.py     # lazy, read-only canonical snapshot membership
|   |-- similarity.py          # injectable BGE-M3 scorer plus offline fixture scorer
|   |-- judge.py               # optional bounded OpenAI structured adapter
|   |-- service.py             # three-layer claim verification
|   `-- policy.py              # fail-closed answer projection
`-- evaluation/
    `-- week10_guardrails.py   # typed dataset loader, matrix/provenance checks and metrics

tests/unit/guardrails/                         # mirrored guardrail behavior
tests/unit/evaluation/test_week10_guardrails.py # evaluator/verifier invariants
tests/integration/test_week10_guardrail_*.py    # RAG and four Agent routes
tests/end_to_end/                               # offline question-to-guarded-answer fixtures
data/evaluation/week10_guardrail_cases.jsonl   # Week 10-only 22-category dataset
evaluation/results/week10_guardrail_*           # reproducible predictions/metrics/manifest/report
scripts/run_week10_guardrail_evaluation.py      # thin runner
scripts/verify_week10_guardrail.py              # thin evidence verifier
scripts/sync_week1_manual_review.py              # typed CSV-to-report synchronization adapter
scripts/run_week2_current_dense_baseline.py      # current non-synthetic dense runner
scripts/run_week4_current_retrieval_benchmark.py # current four-pipeline comparison runner
scripts/run_week5_current_reranker_benchmark.py  # current resumable config runner
evaluation/results/week{2,4,5}_current_*          # current aligned evidence
```

The Agent continues to orchestrate only MCP gateways; it never imports Qdrant or calculator core.
Calculator MCP provenance is adapted into guardrail evidence without an extra retrieval call. The
canonical registry owns its configured path and is lazy/read-only. Evaluation rules stay in the
production evaluation module; scripts only select paths, invoke that logic, and write/report results.
Structured generation owns claim decomposition. Guardrail service owns parser, membership,
grounding, optional judge invocation, aggregation, and output policy. Evaluation can inject
deterministic components but cannot synthesize actual reason codes from expected metadata.

## Week 11 browser and runtime structure

```text
frontend/                         # independent React/Vite/TypeScript app
  Dockerfile                      # Node build stage -> Nginx static stage
  nginx.conf                      # SPA fallback and FastAPI proxy
src/vietnamese_labor_law_assistant/api/
  main.py                         # HTTP routes and error envelopes
  conversation_repository.py      # mutable SQLite adapter only
data/runtime/                     # local mutable SQLite runtime (not canonical data)
compose.yaml                      # Qdrant, index bootstrap, API, frontend
Dockerfile                        # Python API/index-bootstrap image
tests/integration/test_week11_chat_api.py
tests/unit/api/                   # Week 11 API contracts/repository/mapper
tests/end_to_end/fixtures/week11_live_smoke_cases.json # operational, not frozen benchmark
scripts/run_week11_live_smoke.py  # thin public-HTTP smoke orchestrator
```

React is an independent application; the Python package contains no frontend implementation.
The API bounded area contains HTTP and persistence adapters and wires `AgentService`; it does not
contain legal business rules. The calculator remains in `calculator/` and is limited to the
existing Article 20/35 rules. Canonical processed data and benchmark evidence remain protected;
SQLite is mutable runtime state only.

Docker runs Qdrant as a server for concurrent API and MCP access, while the Agent still starts the
project MCP servers as stdio child processes inside the API container. No MCP network service is
created. The frontend calls only FastAPI through the Nginx proxy. Week 11 Docker verification
covered the four services, honest `/ready`, real MCP stdio, HTTP Agent chat, SQLite restart
persistence, and the CPU-only profile.

The router/answer adapter owns bounded structured-output repair, while `RouterOutput` owns general
route/tool/argument invariants; there is no keyword-routing fallback. Guardrail evidence preserves
canonical clause-level `point_labels`, so an explicit point can be validated inside a clause chunk
without changing the canonical source. BGE lifecycle, batching, timeout, and warm-up remain in the
retrieval/guardrail bounded areas rather than request handlers or scripts.

## Week 12 portfolio and release structure

```text
src/vietnamese_labor_law_assistant/evaluation/week12_portfolio.py
tests/unit/evaluation/test_week12_portfolio.py
scripts/generate_week12_portfolio.py
scripts/generate_week12_manual_review_packet.py
scripts/generate_portfolio_assets.py
scripts/validate_week12_release.py
evaluation/results/week12/          # new release evidence only
evaluation/review/                  # unreviewed 24-case packet
docs/evaluation/                    # portfolio methodology/report
docs/diagrams/ and docs/images/     # reproducible sources and PNGs
docs/releases/                      # preparation, checklist, and manual handoff
.github/workflows/ci.yml
```

Week 12 aggregation lives in the existing `evaluation` bounded area and only reads prior evidence.
Scripts remain thin generation/verification adapters. No retrieval, calculator, guardrail, or legal
business rule moved into a script. Pillow is development-only and remains absent from the runtime
Docker sync (`--no-dev`).
