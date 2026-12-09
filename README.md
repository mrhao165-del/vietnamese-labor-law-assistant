# Vietnamese Labor Law AI Assistant

A portfolio-grade, source-grounded legal-information assistant for the Vietnamese Labour Code, with
hybrid retrieval, deterministic calculators, finite Agent orchestration, real MCP stdio tools, and
fail-closed citation verification.

> **Legal disclaimer:** This project supports legal-information lookup. It is not a law firm, does
> not provide professional legal advice, and must not be used as the sole basis for a legal decision.
> Check the current authoritative law and consult a qualified professional when needed.

![Current production architecture](docs/images/architecture.png)

## Problem

General-purpose LLMs can answer fluently while citing the wrong provision or inventing support. This
project constrains answers to a canonical Vietnamese Labour Code snapshot, exposes deterministic
rules through typed tools, and rejects claims that cannot pass citation and semantic checks.

## Scope

The system covers the repository's Vietnamese Labour Code snapshot and the calculator's existing
Article 20/35 rules. It is a local, unauthenticated, single-user portfolio application. It does not
cover every Vietnamese legal instrument, external implementing regulation, case-specific legal
strategy, or legal representation.

## Key features

- React/Vite/TypeScript browser chat with history, citations, verification, sanitized tool traces,
  and up/down feedback.
- Nginx static hosting, SPA fallback, and same-origin proxy to FastAPI.
- Dense BGE-M3 and Vietnamese BM25S/Underthesea retrieval, project-controlled RRF, and BGE reranking.
- Locked production configuration: `R2_H2_C10_O5_L512_B1`.
- Finite LangGraph workflow over project-owned retrieval and calculator MCP clients.
- Real MCP servers run as stdio child processes inside the API container; they are not network MCP
  microservices.
- Deterministic Article 20/35 calculator with canonical legal provenance.
- Claim/citation membership, semantic support checks, and fail-closed output policy.
- Local SQLite conversation, message, feedback, and Case Memory persistence managed via SQLAlchemy 2.0 Core + Alembic (`0001` baseline + `0002` append-only Case Memory tables).
- Reproducible offline evidence and CPU-only Docker Compose delivery.

## Current architecture

```text
Browser
  -> React / Vite / TypeScript
  -> Nginx static frontend + same-origin proxy
  -> FastAPI
       -> SQLite persistence
       -> AssistantService / RequestMode
            -> DIRECT_QA -> existing AgentService / finite LangGraph
                 -> project-owned MCP stdio child: Legal Retrieval
                      -> Qdrant dense retrieval
                      -> Vietnamese BM25S / Underthesea lexical retrieval
                      -> reciprocal-rank fusion + reranker
                 -> project-owned MCP stdio child: Legal Calculator
                      -> deterministic Article 20/35 rules
                 -> fail-closed citation / semantic guardrail
            -> CASE_ANALYSIS -> finite Week 4–8 CaseGraph -> EvidencePlan / DecisionRules / Guardrail v2 / DecisionOptions (stdio MCP)
            -> OUT_OF_SCOPE -> bounded refusal
```

React replaced the earlier Streamlit direction and is the only current frontend. Docker was verified
on CPU; GPU Docker support is not claimed.

## Design evolution and as-built source of truth

Earlier weekly documents record the scope and proposals that existed at that point in the project.
They are preserved for traceability, but the as-built v1.0.0 runtime is React/Vite/TypeScript behind
Nginx, FastAPI/SQLite, and project-owned MCP **stdio** child processes. Streamlit and network or
Streamable HTTP MCP are not part of the implemented production path. See
[design evolution](docs/architecture/design_evolution.md) for the boundary between historical
planning and the current implementation.

## v1.1–v1.3 architecture and Case Memory

The frozen v1.0 direct-QA behavior remains implemented by the existing `AgentService`. The chat
API uses the outer composition `AssistantService -> RequestMode.DIRECT_QA -> existing AgentService`.
`RequestMode.CASE_ANALYSIS` runs the finite `CaseGraph` workflow, and `RequestMode.OUT_OF_SCOPE`
returns the established bounded refusal semantics.

`AgentIntent` and `WorkflowStatus` are unchanged v1.0 backend contracts; clarification remains an
execution outcome, not an outer request mode. `agent/case_graph.py` implements the finite
acyclic LangGraph workflow (`normalize_input -> case_intake -> detect_missing_facts ->
{build_clarification | refine_issues -> evidence_request_skeleton -> optional execute_evidence_plan ->
optional apply_case_rules -> optional verify_case_claims}`), supporting optional multi-turn
`prior_facts`, `prior_candidate_issues`, and per-reference `source_texts_by_ref` while keeping
parameterless `CaseGraph()` fail-closed as `CASE_ANALYSIS_NOT_READY`. The `decision_support/` and
additive `guardrails/` capabilities include typed Case Intake (`enums`, `issues`, `models`,
`protocols`, `intake`), verified canonical chunk `issue_registry.py`, deterministic
`missing_facts.py`, bounded Vietnamese `clarification.py`, `issue_refinement.py` (`RefinedIssue` +
`EvidenceRequestSkeleton`), separate `CaseAnalysisPolicy` (`policies.py`), deterministic
`evidence_plan.py`, zero-LLM version-ready `DecisionRule` / SHA-256 provenance / application
modules (`rules.py`, `provenance.py`, `application.py`, `service.py`), deterministic zero-LLM
`narrative.py`, conditional `DecisionOption` builder (`options.py`), immutable domain-only
Controlled What-If comparison (`what_if.py`, no dedicated HTTP endpoint), pure append-only Case Memory
merge/conflict/projection rules (`case_merge.py`, zero database imports), Week-10 Legal Timeline /
`DatePrecision` calculator date gate / temporal conflict detection (`timeline.py`, zero database or
LLM imports), and Guardrail v2
(`guardrails/claim_kinds.py`, `guardrails/provenance.py`, `guardrails/verifier_registry.py`,
`guardrails/decision_support.py` wrapping unchanged `CitationGuardrailService`), paired with
SQLAlchemy 2.0 Core + Alembic migrations (`api/db_schema.py`, `alembic/`, `api/case_models.py`,
`api/case_repository.py`, `api/case_routes.py`, `api/document_routes.py`),
`document_analysis/` (`models.py`, `protocols.py`, `security.py`, `parser_docx.py`, `parser_pdf.py`
using `pymupdf` strictly without silent OCR, `provenance.py` -> `UserDocumentRef`, and
`service.py`), `agent/case_evidence_executor.py`,
`agent/case_guardrail_runner.py` (per-ref `source_texts_by_ref` isolation across turns), evaluation
modules (`evaluation/case_{intake,missing_facts,refined_issues,evidence_plan,decision_rules,guardrail_v2,options_whatif,memory,timeline,document_analysis}.py`
plus `evaluation/v1_2_review_packets.py`), additive fail-closed API fields (`request_mode`, `case_id`,
`case_summary` filtered by released claims, including `timeline_events` and `temporal_conflicts`),
`/api/v1/cases/{case_id}/documents` untrusted DOCX/PDF upload + `/analysis` + cascade disk cleanup (disabled on
`public` profile until Week 15 auth/rate-limit), controlled Articles 25 & 26 Probation Calculator (`calculate_probation_terms`), and
`v1.2`/`v1.3` React panels (`CaseAnalysisSections` + `LegalTimelineSection` + `CaseDocumentsSection`, backed by `frontend/nginx.conf` `client_max_body_size 11m;`) with fixed
non-legal-advice disclaimer; `v2.0` Week 13 (Blocker #1: Legal Corpus Identity v2) adds backward-compatible versioned `llv2_` chunk IDs, the 5-entity canonical registry, and the 6-gate `data/staging/` review/promotion workflow (`ingestion/{identifiers,document_registry,provision_registry,versioning}.py`, `scripts/stage_legal_document_v2.py`) while keeping the frozen 682-chunk `v1.0` snapshot untouched and passing all **3/3** `LOCKED` Week 13 gates across `20/20` draft cases; and `v2.0` Week 14 (Blocker #2 & #3: Temporal Retrieval, `SourceResolver`, & `RuleResolver`) adds `LegalQueryContext` pre-top_k/pre-RRF half-open `[effective_from, effective_to)` Qdrant/BM25S parity (`retrieval/{temporal,source_resolver}.py`), `AMBIGUOUS_DOCUMENT` -> `CLARIFICATION_REQUIRED` routing across retrieval MCP and `AgentService`/`CaseGraph`, fail-closed `RULE_VERSION_UNAVAILABLE` SHA-256/window sync (`{calculator,decision_support}/rule_resolver.py`), Guardrail v2 anti-stale-version mixing (locked `0.35 / 0.75` thresholds unchanged), and `evaluation/temporal_retrieval_v2.py`, passing all **5/5** `LOCKED` Week 14 gates offline across `40/40` draft cases; `v2.0` Week 15 (Production Hardening, Telemetry, Public Profile Security & MCP Compatibility Spike) adds sanitized telemetry (`common/{logging,telemetry}.py`, `scripts/summarize_telemetry_logs.py`), SQLite `WAL`/`NORMAL` + Alembic `0003_conversation_owner_id` + online backup/restore drill (`api/backup_restore.py`, `scripts/backup_restore_drill.py`), stdlib HS256 Bearer JWT + cross-user ownership isolation + sliding-window `429` & async concurrency `503` overload shedding (`api/{security,rate_limit}.py`), operational runbooks (`docs/operations/`), separate MCP Spec 2026-07-28 compatibility spike (`docs/architecture/mcp_compatibility_spike.md`, deferring SDK migration post-`v2.0` with 0 new dependencies), and CPU load harness (`evaluation/hardening_v2.py`, `scripts/load_test_cpu_v2.py`), passing all **3/3** `LOCKED` Week 15 gates offline across `30/30` draft cases; and `v2.0` Week 16 (Full Evaluation, Adversarial Security Suite & Final Release Artefacts) adds the `36`-case adversarial security suite (`evaluation/security_and_release_v2.py`), independent human-reviewed `126`-row worksheet (`evaluation/review/v2_0_independent_review_packet.csv` exported via `evaluation/v2_0_review_packets.py` and signed by `Trần Phú Hào`: `116 PASS` / `10 CORRECTED` [all applied & verified] / `0 NEEDS_DISCUSSION`; `independent_valid_rows=126`), cross-release regressions (`v1.0` `checked=36 failed=0` & `220/220` article lookup, `v1.1–v1.3`, Frontend `typecheck`/`lint`/`test`/`build`/`npm audit`), latency/checksum reports, and [v2.0 release checklist](docs/releases/v2_0_release_checklist.md) / [v2.0 manifest](docs/releases/v2_0_manifest.json) / [v2.0 release notes](docs/releases/v2_0_release_notes.md), passing all **13/13** `LOCKED` `releases.v2_0` gates offline across `126/126` frozen cases with `0` new dependencies (`RELEASE_READY_FROZEN`; live Docker HTTP `5/5` + real Chromium browser E2E `all_passed: true` + post-E2E `dataset_sha256` holdout freeze completed). Through Week 12
(`v1.3`), all **17/17** `LOCKED` `v1_3` gates pass offline across `102/102` frozen cases (5 Case Memory `16/16`, 4 Legal Timeline `24/24`, 6 Secure Document Analysis `30/30`, and 2 Contract Analysis & Controlled Calculator `32/32` with `contract_vs_law_provenance_conflation_count == 0`); in
`v1.2`, all
18 offline gates and all 3 live CPU LLM gates (`gemini-3.1-flash-lite`, `8/8` turns,
`p50=15893.099 ms <= 30000`, `p95=49818.454 ms <= 60000`, `max_llm_calls=2 <= 3`) pass; and in `v1.1`, opt-in live `CaseIntake` runs on `gemini-3.1-flash-lite` pass `candidate_issue_macro_f1` (`0.9545 >= 0.88`) and `critical_issue_recall` (`1.0 >= 0.95`) while strict exact-tuple intake extraction scores (`overall_fact_f1=0.4444` holdout) remain below locked targets without lowering thresholds (`v1_1_live_intake_{dev,holdout}.json`). Independent human review by `Trần Phú Hào` (`v1.1` dev `10/10`, `v1.1` holdout `8 PASS / 4 CORRECTED`, `v1.2` `86 PASS / 14 CORRECTED`, `v1.3` `95 PASS / 7 CORRECTED`, `v2.0` `116 PASS / 10 CORRECTED`), live Docker/browser E2E smoke, and `v1.1–v2.0` `dataset_sha256` holdout freeze are complete (`thresholds_registry.json`). See the
[Decision Support boundary ADR](docs/architecture/adr_decision_support_boundary.md),
[Guardrail v2 provenance ADR](docs/architecture/adr_guardrail_v2_provenance.md),
[Persistence & Case Memory ADR](docs/architecture/adr_persistence_case_memory.md),
[Document Analysis boundary ADR](docs/architecture/adr_document_analysis_boundary.md),
[Temporal Corpus Identity v2 ADR](docs/architecture/adr_temporal_identity_v2.md),
[MCP compatibility spike](docs/architecture/mcp_compatibility_spike.md),
[v1.3 lockfile manifest](docs/releases/v1_3_lockfile_manifest.json),
[v1.1 release notes](docs/releases/v1_1_release_notes.md),
[v1.2 release notes](docs/releases/v1_2_release_notes.md),
[v1.3 release notes](docs/releases/v1_3_release_notes.md),
[v2.0 release notes](docs/releases/v2_0_release_notes.md),
[v2.0 release checklist](docs/releases/v2_0_release_checklist.md),
[v2.0 manifest](docs/releases/v2_0_manifest.json), and
[v1.1–v2.0 Decision Support specs and roadmap](docs/decision_support/README.md).

## RAG pipeline

![RAG pipeline](docs/images/rag-pipeline.png)

The production path embeds the question with `BAAI/bge-m3`, retrieves dense candidates from Qdrant,
and retrieves lexical candidates from a BM25S index tokenized with Underthesea. Project-owned
reciprocal-rank fusion combines ranks without directly adding incompatible scores. The locked
`BAAI/bge-reranker-v2-m3` stage reranks 10 candidates to 5 contexts using maximum length 512 and
batch size 1.

## Agent and MCP workflow

![Finite Agent graph](docs/images/agent-graph.png)

The structured router chooses retrieval, calculator, combined, out-of-scope, or clarification paths.
The graph is finite: it cannot enter a free-form tool loop. Retrieval and calculation go through
allowlisted project MCP clients and stdio servers. The Agent never accesses Qdrant or calculator
business rules directly.

## Citation verification and fail-closed behavior

Generated claims carry structured citation IDs. The guardrail checks citation syntax, membership in
the bounded retrieved/calculator evidence, canonical source identity, and semantic support. Missing,
wrong, or unsupported evidence produces a safe `UNSUPPORTED` or `INSUFFICIENT_CONTEXT` result instead
of an ungrounded answer. Thresholds remain 0.35/0.75; the optional LLM judge is disabled by default.

## Browser UI

The UI provides conversation navigation, message persistence, citation cards, verification details,
sanitized tool traces, and feedback. The browser calls only FastAPI through Nginx. It never receives
an API key or calls the LLM, Qdrant, or MCP directly.

The required UI evidence was captured from a real local runtime and manually verified:

![Chat response with citations](docs/images/ui-chat-citation.png)

![Calculator result with tool trace](docs/images/ui-calculator-trace.png)

![Fail-closed insufficient-context response](docs/images/ui-guardrail-or-clarification.png)

Capture conditions and the exact scenarios are recorded in the
[manual screenshot checklist](docs/releases/ui_screenshot_checklist.md). A demo video is
**intentionally omitted from the v1.0.0 scope by the project owner**. This repository does not claim
that a demo video exists.

## Technology stack

| Area | Technology |
| --- | --- |
| Frontend | React 18, TypeScript, Vite, Tailwind CSS, Nginx |
| API and persistence | FastAPI, Pydantic, Uvicorn, SQLite |
| Retrieval | BGE-M3, Qdrant, BM25S, Underthesea, RRF, BGE reranker |
| Agent and tools | LangGraph, MCP Python SDK, project-owned stdio clients/servers |
| Safety | Canonical source registry, citation parser, BGE semantic scorer, fail-closed policy |
| Tooling | Python 3.11, uv, Ruff, Pyright, Pytest/coverage, npm, Docker Compose |

## Evaluation methodology

The portfolio keeps retrieval and system metrics separate:

- **V1_DENSE:** current BGE-M3 dense baseline.
- **V2_HYBRID:** dense + Vietnamese lexical + RRF, without reranking.
- **V3_HYBRID_RERANKER:** locked production retrieval configuration.
- **V4_MCP_AGENT_GUARDRAIL:** separate 40-case Agent and 40-case guardrail offline contract suites.

V1–V3 use the same frozen DEV split (42 questions; 23 retrieval-eligible) and aligned corpus/dataset
checksums. TEST was not used for tuning. Faithfulness, response relevancy, and answer correctness are
not reported because no reproducible judge-backed metric exists in the repository.

See [methodology](docs/evaluation/methodology.md) and the
[row-level JSON](evaluation/results/week12/benchmark_summary.json).

## Benchmark results

![Retrieval benchmark](docs/images/evaluation-chart.png)

| Tier | Split / sample | Hit@1 | Recall@5 | MRR | Mean / P95 latency |
| --- | --- | ---: | ---: | ---: | ---: |
| V1 Dense | DEV 42 (23 eligible) | 0.8696 | 1.0000 | 0.9217 | 620.18 / 263.69 ms |
| V2 Hybrid | DEV 42 (23 eligible) | 0.7826 | 1.0000 | 0.8841 | 250.90 / 290.74 ms |
| V3 Hybrid + reranker | DEV 42 (23 eligible) | 0.9565 | 1.0000 | 0.9783 | 3706.07 / 4999.47 ms |

The preserved offline V4 contract suites remain 40 Agent and 40 guardrail cases. The final
post-remediation V4 live evaluation adds 87 real Docker/LLM CPU attempts: route/tool selection was
87/87, explicitly asserted parameters 22/22, clarification 19/19, canonical citation validity
61/61, with zero timeouts or runner errors. Mean/P95 end-to-end latency was 11.632/25.848 seconds;
complex CPU-only requests may take several or tens of seconds. See the
[final Agent/guardrail report](docs/evaluation/final_agent_guardrail.md). V1-V3 retrieval results were
not changed.

## Repository structure

```text
src/vietnamese_labor_law_assistant/  production Python package
  api/ agent/ calculator/ common/ evaluation/ generation/
  guardrails/ ingestion/ mcp_clients/ mcp_servers/ retrieval/ decision_support/
frontend/                            React/Vite/TypeScript application
data/                                protected source, processed, and evaluation data
evaluation/results/                  benchmark and verification evidence
evaluation/review/                   Week 12 manual-review packet
scripts/                             thin operational/generation entry points
tests/                               unit, integration, and end-to-end tests
docs/                                architecture, evaluation, and release documentation
```

Business logic stays in the production package. Scripts, API routes, and MCP servers are adapters.

## Prerequisites

- Git.
- Python 3.11 and [uv](https://docs.astral.sh/uv/).
- Node.js 20+ and npm for local frontend development.
- Docker Desktop with Docker Compose for clone-to-run.
- A valid private provider credential and network access for live Agent responses.

The canonical processed snapshot and lexical index are versioned project inputs. Model caches,
runtime databases, `.env`, `node_modules`, and `frontend/dist` are local/generated.

## Local development

```powershell
uv sync --all-groups --frozen
uv run uvicorn vietnamese_labor_law_assistant.api.main:app --host 127.0.0.1 --port 8000
```

In another terminal:

```powershell
Set-Location frontend
npm ci
npm run dev
```

Use `frontend/.env.example` only for the public local Vite base URL. Never put credentials in
`VITE_*` variables.

## Docker clone-to-run

The verified path is CPU-only:

```powershell
git clone <repository-url>
Set-Location vietnamese-labor-law-assistant
Copy-Item .env.example .env
# Edit .env privately and set a valid provider credential.
docker compose --env-file .env config --quiet
docker compose --env-file .env up -d --build --wait
docker compose --env-file .env ps
```

Open `http://localhost:8080/` and verify `http://localhost:8080/ready`. The first startup may download
models and bootstrap Qdrant. Named volumes retain Qdrant and SQLite state.

Stop without deleting persistent volumes:

```powershell
docker compose --env-file .env down
```

## External environment-file handling

To keep credentials outside the clone, point both Compose interpolation and service `env_file` at the
same absolute file:

```powershell
$env:APP_ENV_FILE = 'D:\private\vietnamese-labor-law.env'
docker compose --env-file $env:APP_ENV_FILE config --quiet
docker compose --env-file $env:APP_ENV_FILE up -d --build --wait
```

Do not copy the external file into the repository. `.env` and `.env.*` remain ignored except
`.env.example`.

## API overview

- `GET /health` — process liveness.
- `GET /ready` — corpus, retrieval, reranker, LLM configuration, semantic scorer, and SQLite checks.
- `POST /api/v1/chat` — finite Agent chat (supports optional `case_id` resume for `CASE_ANALYSIS`).
- `GET|POST /api/v1/cases`, `GET|DELETE /api/v1/cases/{id}`, `GET /api/v1/cases/{id}/timeline`, `GET /api/v1/cases/{id}/facts`, `POST /api/v1/cases/{id}/facts/correct`, `POST /api/v1/cases/{id}/conversations/{conversation_id}` — append-only Case Memory, Legal Timeline & cascade delete (`X-Owner-ID` enforced when `DEPLOYMENT_PROFILE=public`).
- `GET|POST /api/v1/conversations` — local conversation history.
- `GET /api/v1/conversations/{id}/messages` and `DELETE /api/v1/conversations/{id}`.
- `PUT /api/v1/messages/{id}/feedback`.
- Existing direct search/source/RAG endpoints under `/api/v1/`.
- `GET /openapi.json` — generated API contract.

## Testing and quality gates

```powershell
python .agents/skills/project-quality-gate/scripts/run_project_quality_gate.py
Set-Location frontend
npm ci
npm run typecheck
npm run lint
npm run build
npm audit --omit dev --audit-level high
```

Week 12 also validates benchmark schema/reproducibility, diagram regeneration, documentation paths,
protected artefacts, ignored runtime files, and Compose configuration. Live LLM/Docker smoke remains
a documented release gate because it requires credentials, models, network access, and Docker.

## Security and privacy

- Secrets are runtime-only; the frontend never receives them.
- MCP children receive an allowlisted environment rather than the full API environment.
- Tool traces and public errors omit prompts, tokens, exception text, and secret-bearing fields.
- Canonical data is read-only in Compose; mutable SQLite data uses a separate named volume.
- No authentication or multi-user isolation is implemented. Do not expose this local deployment to
  untrusted networks.
- Conversations may contain personal facts. Delete local history when it is no longer required.

## Known limitations

- Live Agent responses depend on provider availability, credentials, and network behavior.
- The legal corpus is a snapshot and may not reflect later amendments or external regulations.
- The calculator supports only its existing Article 20/35 rules. Article 35(2) no-notice cases take
  precedence over ordinary duration-based notice and preserve external or clarification qualifiers.
- Fail-closed verification can reject a useful but insufficiently supported answer.
- SQLite is local, unauthenticated, and single-user.
- CPU Docker has evidence; GPU Docker does not.
- Round-1, round-2, and round-3 human evidence is preserved. All three round-3 cases passed
  independent review; final technical validation also passed.
- The required genuine UI screenshots are complete. License choice, tag, and GitHub Release remain
  manual actions after technical/review completion. The demo video is intentionally omitted from
  v1.0.0 and is not a release requirement.

## UI scenario coverage

1. Ask what Article 135 says and inspect citations.
2. Ask the notice period for an indefinite contract.
3. Ask the 24-month combined calculator-and-legal-basis question.
4. Ask about traffic penalties and observe the out-of-scope refusal.
5. Ask for Article 999 and observe insufficient context.
6. Ask about two valid articles, then a valid/missing pair.
7. Add feedback, reload, and confirm SQLite persistence.

The required evidence covers scenarios 1, 2, and 5 above. The
[manual screenshot checklist](docs/releases/ui_screenshot_checklist.md) records the completed files.
Do not create mock screenshots or record a video for this release.

## Reproducibility

The versioned [final release manifest](evaluation/results/week12/final_release_manifest.json)
identifies the current post-remediation candidate while preserving historical release and remediation
manifests unchanged. It records the corpus, dataset, split, lockfiles, Compose candidate, review
archives, config, and guardrail thresholds without secrets. See
[manifest documentation](docs/releases/final_release_manifest.md).

## Release status

The Week 12 remediation PR has been merged into `main`, and the project owner confirms GitHub Actions
are green. Independent round-3 review, final technical validation, and the final local release-prep
gate passed. Remaining gates are GitHub README rendering review after the release-prep PR, an
annotated tag, GitHub Release publication, and profile updates. The required three genuine UI
screenshots are present in `docs/images/`. A demo video is intentionally omitted from v1.0.0. See the
[release checklist](docs/releases/release_checklist.md) and the draft
[v1.0.0 release notes](docs/releases/v1.0.0_release_notes.md), plus the
[final readiness report](docs/releases/v1.0.0_final_readiness.md).

## License

This repository is licensed under the [MIT License](LICENSE). The license does not replace the rights
or terms that govern third-party dependencies, models, or the legal-source snapshot; see the
acknowledgements and source attribution below.

## Acknowledgements and data attribution

The project uses the Vietnamese Labour Code source snapshot documented by
`data/raw/source_metadata.json`. Retrieval uses BAAI BGE models, Qdrant, BM25S, and Underthesea;
orchestration uses LangGraph and MCP; the product uses FastAPI, React, Vite, Nginx, and SQLite.
