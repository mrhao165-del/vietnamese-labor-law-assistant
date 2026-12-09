# Vietnamese Labor Law AI Assistant

[![Release](https://img.shields.io/badge/release-v2.0.0-16a34a?style=flat-square)](docs/releases/v2_0_release_notes.md)
[![Python](https://img.shields.io/badge/python-3.11+-2563eb?style=flat-square)](pyproject.toml)
[![Frontend](https://img.shields.io/badge/frontend-React%2018%20%7C%20TypeScript-0284c7?style=flat-square)](frontend/package.json)
[![Retrieval](https://img.shields.io/badge/retrieval-BGE--M3%20%2B%20BM25S%20%2B%20Qdrant-0f766e?style=flat-square)](docs/evaluation/methodology.md)
[![Orchestration](https://img.shields.io/badge/agent-LangGraph%20%2B%20MCP%20stdio-7c3aed?style=flat-square)](docs/architecture/mcp_compatibility_spike.md)
[![License](https://img.shields.io/badge/license-MIT-475569?style=flat-square)](LICENSE)

> **Legal disclaimer:** This project provides source-grounded Vietnamese labor-law lookup and conditional decision support. It is **not** a law firm, does **not** provide professional legal advice or binding legal opinions, and must **not** be used as the sole basis for legal decisions. Always consult authoritative legal texts and qualified counsel when needed.

A source-grounded, CPU-first legal assistant built for **Bộ luật Lao động 2019 (45/2019/QH14)**. It combines hybrid dense/lexical retrieval, deterministic statutory calculators, finite LangGraph orchestration over project-owned MCP `stdio` tools, isolated untrusted contract upload analysis, temporal version filtering, and fail-closed claim-level verification.

---

## Table of Contents

- [Key Capabilities](#key-capabilities)
- [Architecture & Diagrams](#architecture--diagrams)
  - [End-to-End `v2.0` System Architecture](#end-to-end-v20-system-architecture)
  - [Dual-Mode Orchestration (`DIRECT_QA` & `CASE_ANALYSIS`)](#dual-mode-orchestration-direct_qa--case_analysis)
  - [Temporal Hybrid Retrieval & Guardrail v2 Verification](#temporal-hybrid-retrieval--guardrail-v2-verification)
  - [Visual Diagrams & UI Evidence](#visual-diagrams--ui-evidence)
- [Technology Stack & Repository Layout](#technology-stack--repository-layout)
- [Evaluation & `v2.0.0` Verification](#evaluation--v200-verification)
- [Quick Start](#quick-start)
- [API & Security Profiles](#api--security-profiles)
- [Testing & Quality Gates](#testing--quality-gates)
- [Documentation Index](#documentation-index)
- [Known Limitations & License](#known-limitations--license)

---

## Key Capabilities

| Area | Implemented Capabilities (`v1.0` → `v2.0.0`) |
| --- | --- |
| **Direct Q&A & Deterministic Calculators** | Hybrid retrieval (`R2_H2_C10_O5_L512_B1`: Qdrant dense `BAAI/bge-m3` + Underthesea/BM25S + RRF + `BAAI/bge-reranker-v2-m3`), deterministic statutory calculators for **Articles 20, 25, 26, and 35**, and bounded `AgentService` (`AGENT_MAX_TOOL_CALLS=3`). |
| **Finite Decision Support (`CASE_ANALYSIS`)** | Outer `AssistantService` routing (`DIRECT_QA` / `CASE_ANALYSIS` / `OUT_OF_SCOPE`), quote-anchored `CaseIntake`, deterministic missing-fact clarification, `RefinedIssue` & `EvidencePlan`, zero-LLM versioned `DecisionRule` engine (16 active rules), conditional `DecisionOption`s, and domain-only Controlled What-If comparison. |
| **Case Memory, Legal Timeline & Contracts** | Append-only SQLite `WAL` Case Memory with Alembic (`0001`–`0003`) & `BEFORE UPDATE` trigger, 5-level `DatePrecision` calculator date gate & conflict alerts, and isolated `document_analysis/` (12-layer `.docx`/text-`.pdf` defense, zero silent OCR -> `NEEDS_OCR`, `USER_DOCUMENT` vs `CANONICAL_LAW` comparison with `0` provenance conflations). |
| **Temporal Identity & Safe Hardening (`v2.0`)** | 5-entity `ingestion/` Corpus Identity v2 (`llv2_` + 6-gate `data/staging/` promotion preserving the 682 frozen `v1.0` chunks), pre-`top_k`/pre-RRF `[effective_from, effective_to)` Qdrant/BM25S filtering, `SourceResolver` (`AMBIGUOUS_DOCUMENT -> CLARIFICATION_REQUIRED`), fail-closed `RuleResolver`, anti-stale-version Guardrail v2, HS256 Bearer JWT (`public` profile), `429`/`503` overload guards, redacted telemetry, and online SQLite backup/restore drill. |

---

## Architecture & Diagrams

### End-to-End `v2.0` System Architecture

```mermaid
flowchart LR
    U["Browser User"] --> FE["React 18 / Vite / Tailwind SPA"]
    FE --> NX["Nginx Static + Same-Origin Proxy"]
    NX -->|"/api/v1/*, /ready, /health"| API["FastAPI API Layer + Security & Rate Limit"]

    API --> DB[("SQLite WAL + Alembic 0003")]
    API --> DOC["document_analysis/ (Untrusted Upload Boundary)"]
    API --> AS["AssistantService (Mode Router)"]

    AS -->|"DIRECT_QA"| AG["AgentService (Finite LangGraph)"]
    AS -->|"CASE_ANALYSIS"| CG["CaseGraph (Finite Acyclic LangGraph)"]
    AS -->|"OUT_OF_SCOPE"| OOS["Bounded Safe Refusal"]

    AG -->|"MCP stdio child"| MCPR["MCP Server: legal_retrieval"]
    AG -->|"MCP stdio child"| MCPC["MCP Server: legal_calculator"]
    CG -->|"MCP stdio batch"| MCPR
    CG -->|"MCP stdio batch"| MCPC

    MCPR --> SR["SourceResolver + Temporal Filter"]
    SR --> QD[("Qdrant Dense BGE-M3")]
    SR --> BM["BM25S + Underthesea"]
    MCPC --> CALC["Deterministic Rules (Art. 20/25/26/35) + RuleResolver"]

    AG --> GR1["CitationGuardrailService (0.35 / 0.75)"]
    CG --> GR2["Guardrail v2 (ClaimVerifierRegistry + Anti-Stale Gate)"]
    GR1 --> API
    GR2 --> API
```

### Dual-Mode Orchestration (`DIRECT_QA` & `CASE_ANALYSIS`)

```mermaid
flowchart TD
    IN["POST /api/v1/chat (+ optional case_id & documents)"] --> MR["Mode Router (RequestMode)"]

    MR -->|"OUT_OF_SCOPE"| R_OOS["Safe Scope Refusal"]
    MR -->|"DIRECT_QA"| D_R["Structured Router (max 3 tool calls)"]
    D_R -->|"retrieval / calculator / combined"| D_MCP["Allowlisted MCP stdio Tools"]
    D_R -->|"ambiguous document / over limit"| D_CL["Clarification (No Premature Answer)"]
    D_MCP --> D_ANS["Grounded Generation + Citation Guardrail"]
    D_ANS --> OUT["Validated ChatResponse"]

    MR -->|"CASE_ANALYSIS"| C_N["normalize_input + load prior facts/documents"]
    C_N --> C_I["case_intake (UNVERIFIED user facts)"]
    C_I --> C_M["detect_missing_facts + DatePrecision Gate"]
    C_M -->|"critical facts missing"| C_CL["build_clarification (Deduplicated Questions)"]
    C_M -->|"facts sufficient"| C_REF["refine_issues -> evidence_request_skeleton"]
    C_REF --> C_EX["execute_evidence_plan (MCP stdio)"]
    C_EX --> C_RL["apply_case_rules (16 rules + RuleResolver)"]
    C_RL --> C_GR["verify_case_claims (Guardrail v2 Zero-Leakage Filter)"]
    C_GR --> OUT
```

### Temporal Hybrid Retrieval & Guardrail v2 Verification

```mermaid
flowchart LR
    Q["Query + LegalQueryContext (as_of_date, doc_ref)"] --> RES["SourceResolver"]
    RES -->|"ambiguous"| CL["AMBIGUOUS_DOCUMENT -> CLARIFICATION_REQUIRED"]
    RES -->|"resolved target"| PRE["Pre-top_k / Pre-RRF Predicate [effective_from, effective_to), non-DRAFT"]

    PRE --> DENSE["Dense BGE-M3 in Qdrant"]
    PRE --> LEX["Underthesea + BM25S Lexical"]
    DENSE --> RRF["Reciprocal Rank Fusion (Candidate k=10)"]
    LEX --> RRF
    RRF --> RR["BAAI/bge-reranker-v2-m3 (Top k=5, L=512, B=1)"]

    RR --> CLAIMS["Typed Claims (FACT, LEGAL, CALCULATION, APPLICATION, OPTION, RECOMMENDATION)"]
    CLAIMS --> GV2["Guardrail v2: Provenance Isolation + Anti-Stale Mixing + Semantic Support (0.35 / 0.75)"]
    GV2 -->|"all checks pass"| PASS["SUPPORTED Response + Citations + Disclaimer"]
    GV2 -->|"missing, stale, or conflated"| FAIL["Fail-Closed (UNSUPPORTED / INSUFFICIENT_CONTEXT)"]
```

### Visual Diagrams & UI Evidence

- Generated v1.0 baseline PNG architecture diagram (`docs/images/architecture.png`) and benchmark chart (`docs/images/evaluation-chart.png`) are verified in CI by `scripts/generate_portfolio_assets.py --check`.
- Standalone Mermaid sources live in [docs/diagrams/](docs/diagrams/).

<details>
<summary>Expand generated PNG diagrams &amp; verified UI screenshots (<code>docs/images/</code>)</summary>

| Artifact | Preview |
| --- | --- |
| **System Architecture PNG** | ![Architecture PNG](docs/images/architecture.png) |
| **RAG Pipeline PNG** | ![RAG Pipeline PNG](docs/images/rag-pipeline.png) |
| **Agent Graph PNG** | ![Agent Graph PNG](docs/images/agent-graph.png) |
| **Retrieval Benchmark Chart** | ![Benchmark Chart](docs/images/evaluation-chart.png) |
| **UI — Citations** | ![Chat response with citations](docs/images/ui-chat-citation.png) |
| **UI — Calculator Trace** | ![Calculator result with tool trace](docs/images/ui-calculator-trace.png) |
| **UI — Fail-Closed Guardrail** | ![Fail-closed insufficient-context response](docs/images/ui-guardrail-or-clarification.png) |

</details>

---

## Technology Stack & Repository Layout

| Layer | Technologies |
| --- | --- |
| **Frontend** | React 18, TypeScript, Vite 5, Tailwind CSS, Nginx |
| **API & Persistence** | FastAPI, Pydantic, Uvicorn (`--workers 1`), SQLAlchemy 2.0 Core, Alembic (`0001`–`0003`), SQLite `WAL` |
| **Retrieval & NLP** | `BAAI/bge-m3`, Qdrant `v1.16.2`, `bm25s`, `underthesea`, Reciprocal Rank Fusion, `BAAI/bge-reranker-v2-m3` |
| **Agent & MCP** | LangGraph, MCP Python SDK (`mcp>=1.28.1,<2`), project-owned stdio servers (`legal_retrieval`, `legal_calculator`) |
| **Safety & Document Analysis** | Canonical source registry, Guardrail v2 provenance & semantic scorer, `pymupdf` (`NEEDS_OCR`, no silent OCR), `python-docx` |
| **Quality & Tooling** | Python 3.11, `uv`, Ruff, Pyright, Pytest (`--cov`), Node `npm test` (`esbuild`), Docker Compose |

```text
src/vietnamese_labor_law_assistant/   # Production Python package (bounded areas)
  ├── api/                            # FastAPI routes, SQLite/Alembic repos, JWT security, rate limiting, backup/restore
  ├── common/                         # Settings, secret/PII-redacted structlog, telemetry summaries
  ├── ingestion/                      # Canonical DOCX parser, v1.0 ll_* chunks, v2.0 5-entity registry & staging workflow
  ├── retrieval/                      # Dense BGE-M3, BM25S/Underthesea, RRF, reranker, temporal filtering, SourceResolver
  ├── generation/                     # Prompts, structured answer contracts, OpenAI-compatible LLM adapter
  ├── calculator/                     # Pure deterministic Art. 20/25/26/35 rules, SHA-256 provenance, RuleResolver
  ├── mcp_servers/ & mcp_clients/     # Thin stdio MCP adapters over retrieval & calculator services
  ├── agent/                          # Finite Direct-QA LangGraph & finite acyclic CaseGraph orchestration
  ├── decision_support/               # Case intake, missing facts, rules, options, What-If, Case Memory merge, timeline, comparison
  ├── document_analysis/              # Isolated untrusted DOCX/PDF parser, 12-layer upload defense, contract clause extraction
  ├── guardrails/                     # Citation parser, BGE semantic scorer, Guardrail v2 verifiers & anti-stale gate
  └── evaluation/                     # Versioned evaluation harnesses, metrics, & review packet generators
frontend/                             # React/Vite/TypeScript SPA + Nginx proxy config
alembic/                              # SQLite schema migrations (0001 baseline -> 0003 owner_id)
data/                                 # Protected canonical law corpus (raw/processed) & frozen evaluation datasets
evaluation/results/                   # Reproducible benchmark & verification JSON artefacts
scripts/                              # Thin operational/verification CLIs
tests/                                # Offline unit, integration, and end-to-end test suites
docs/                                 # Core ADRs, governance specs, runbooks, release notes, diagrams, and PNG assets
```

---

## Evaluation & `v2.0.0` Verification

### Retrieval Benchmark (`R2_H2_C10_O5_L512_B1` on DEV 42 / 23 Retrieval-Eligible)

| Tier | Config | Hit@1 | Recall@5 | MRR | Mean / P95 Latency |
| --- | --- | ---: | ---: | ---: | ---: |
| **V1 Dense** | `L0_DENSE_CURRENT` | 0.8696 | 1.0000 | 0.9217 | 620.18 / 263.69 ms |
| **V2 Hybrid** | `H2_DENSE_UNDERTHESEA_RRF` | 0.7826 | 1.0000 | 0.8841 | 250.90 / 290.74 ms |
| **V3 Hybrid + Reranker (Locked)** | `R2_H2_C10_O5_L512_B1` | **0.9565** | **1.0000** | **0.9783** | 3706.07 / 4999.47 ms |

### Cross-Release Verification & Freeze Summary

| Release | Readiness Status | Offline Gates | Human Legal Review (`Trần Phú Hào`) | Live & E2E Evidence |
| --- | --- | --- | --- | --- |
| **`v1.0.0`** | Frozen baseline intact | `checked=36 failed=0` + `220/220` article lookup | Round 1–3 preserved | V4 87/87 route/tool (`11.632s` mean / `25.848s` p95); CPU Docker smoke `PASS` |
| **`v1.1`** | `RELEASE_READY_FROZEN_PARTIAL_LIVE_GATES` | Deterministic workflow gates `PASS` (`0` critical leakage) | Dev `10/10 PASS`; Holdout `8 PASS / 4 CORRECTED` | Live `gemini-3.1-flash-lite` intake: issue F1 `0.9545` (`>= 0.88`), recall `1.0` (`>= 0.95`); strict exact-tuple F1 `0.4444` (below locked target, reported candidly) |
| **`v1.2`** | `RELEASE_READY_FROZEN` | **18/18** `LOCKED` gates `PASS` | `100` rows: `86 PASS`, `14 CORRECTED`, `0 NEEDS_DISCUSSION` | Live CPU `gemini-3.1-flash-lite` **3/3** `PASS` (`8/8` turns, `p50=15893.099 ms`, `p95=49818.454 ms`, `max_llm_calls=2`) |
| **`v1.3`** | `RELEASE_READY_FROZEN` | **17/17** `LOCKED` gates `PASS` (`102/102` cases) | `102` rows: `95 PASS`, `7 CORRECTED`, `0 NEEDS_DISCUSSION` | Live Docker HTTP `5/5` + headless Chromium E2E (`0` console/JS errors) |
| **`v2.0.0`** | `RELEASE_READY_FROZEN` | **13/13** `LOCKED` gates `PASS` (`126/126` cases) | `126` rows: `116 PASS`, `10 CORRECTED`, `0 NEEDS_DISCUSSION` | CPU load `32/32` (`0` violations); Week 11 smoke `11/11`; `v2.0` Docker HTTP `5/5` + headless Chromium E2E `all_passed: true`; [v2.0 Summary](evaluation/results/decision_support/v2_0/v2_0_release_summary.json) |

---

## Quick Start

### Prerequisites

- Git, Python 3.11+, and [uv](https://docs.astral.sh/uv/)
- Node.js 20+ and npm (for local frontend development/tests)
- Docker Desktop with Docker Compose (CPU-only verified path)
- OpenAI-compatible LLM credential (e.g., Gemini via `OPENAI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/`)

### Docker Clone-to-Run (CPU Profile)

```powershell
git clone https://github.com/mrhao165-del/vietnamese-labor-law-assistant.git
Set-Location vietnamese-labor-law-assistant
Copy-Item .env.example .env
# Edit .env privately and set OPENAI_API_KEY, OPENAI_BASE_URL, and LLM_MODEL.

docker compose --env-file .env config --quiet
docker compose --env-file .env up -d --build --wait
docker compose --env-file .env ps
```

Open `http://localhost:8080/` and verify `http://localhost:8080/ready`. Named volumes (`qdrant_server_storage` and `runtime`) persist Qdrant and SQLite state across restarts (`docker compose --env-file .env down`).

> To keep credentials outside the repository, point `APP_ENV_FILE` and `--env-file` to an external env file path; `.env` and `.env.*` (except `.env.example`) remain ignored.

### Local Development

```powershell
uv sync --all-groups --frozen
uv run uvicorn vietnamese_labor_law_assistant.api.main:app --host 127.0.0.1 --port 8000
```

In a second terminal:

```powershell
Set-Location frontend
npm ci
npm run dev
```

---

## API & Security Profiles

| Endpoint | Purpose |
| --- | --- |
| `GET /health` | Process liveness check |
| `GET /ready` | Corpus, Qdrant, sparse index, locked reranker, LLM config, semantic scorer, SQLite, and `public_auth_configured` checks |
| `POST /api/v1/chat` | Finite Agent / Case Analysis endpoint (optional `case_id`, `conversation_id`) |
| `GET /api/v1/cases`, `POST /api/v1/cases`, `GET\|DELETE /api/v1/cases/{id}` | Persistent Case Memory, Legal Timeline (`/timeline`), Facts (`/facts`, `/facts/correct`) & cascade cleanup |
| `POST /api/v1/cases/{id}/documents`, `GET .../analysis`, `DELETE .../{doc_id}` | Untrusted `.docx`/`.pdf` upload (`<= 10 MB`), contract comparison vs law, and attachment removal |
| `GET\|POST /api/v1/conversations`, `GET .../messages`, `DELETE .../{id}` | Conversation & message history (`WAL` persistence) |
| `PUT /api/v1/messages/{id}/feedback` | User feedback persistence |
| `GET /openapi.json` | Machine-readable FastAPI schema |

### Deployment Profiles (`local` vs `public` vs `scale`)

- **`local` (default):** Unauthenticated localhost workspace with 12-layer upload security enabled for single-user evaluation.
- **`public`:** Requires `PUBLIC_JWT_SIGNING_KEY` (>= 32 chars HS256 JWT; spoofed `X-Owner-ID` ignored; `/ready` fails `503` if missing), strict cross-owner isolation across conversations and cases, `PUBLIC_RATE_LIMIT_ENABLED=true` (`429`), bounded heavy concurrency (`503`), and fail-closed uploads (`403 PUBLIC_UPLOAD_DISABLED` unless explicitly unlocked). See [deployment_profiles.md](docs/operations/deployment_profiles.md).
- **`scale`:** Multi-worker/PostgreSQL migration guidance documented in [deployment_profiles.md](docs/operations/deployment_profiles.md) (deferred until CPU profiling justifies scaling).

---

## Testing & Quality Gates

```powershell
# 1. Canonical Python quality gate (lockfile, Ruff format/lint, Pyright, Pytest + cov >= 82%, 2 stdio MCP demos)
uv run python .agents/skills/project-quality-gate/scripts/run_project_quality_gate.py

# 2. Protected data, release checksums, links, assets & Compose validation
uv run python scripts/validate_frozen_evidence_bytes.py
uv run python scripts/validate_week12_release.py
uv run python scripts/generate_portfolio_assets.py --check
uv run python .agents/skills/protected-artifact-guard/scripts/scan_protected_diff.py
docker compose --env-file .env.example config --quiet

# 3. Frontend checks & offline tests
Set-Location frontend
npm ci
npm run typecheck
npm run lint
npm test
npm run build
npm audit --omit dev --audit-level high
```

---

## Documentation Index

| Document | Description |
| --- | --- |
| [Repository Structure](docs/architecture/repository_structure.md) | `src/` layout, bounded areas, and dependency rules |
| [Design Evolution](docs/architecture/design_evolution.md) | Architectural evolution from `v1.0` through as-built releases |
| [ADRs (`docs/architecture/`)](docs/architecture/adr_temporal_identity_v2.md) | Temporal Corpus Identity v2, Guardrail v2, Decision Support, Document Analysis & MCP Spike |
| [Decision Support Specs](docs/decision_support/README.md) | 16-week roadmap, governance rules, thresholds registry (`v1.1`–`v2.0`) |
| [Evaluation Methodology](docs/evaluation/methodology.md) | V1–V4 retrieval and system evaluation methodology |
| [Operational Runbooks](docs/operations/deployment_profiles.md) | Deployment profiles, [Backup & Restore](docs/operations/backup_restore.md), [Index Checksums](docs/operations/index_rebuild_and_checksums.md) |
| [Release Notes `v2.0`](docs/releases/v2_0_release_notes.md) | Full `v2.0` deliverables, freeze state, and [v2.0 Checklist](docs/releases/v2_0_release_checklist.md) / [Manifest](docs/releases/v2_0_manifest.json) |
| [Changelog](CHANGELOG.md) | Versioned release history (`v1.0.0` → `v2.0.0`) |

---

## Known Limitations & License

- **Corpus snapshot:** Grounded in the versioned **Bộ luật Lao động 2019 (45/2019/QH14)** snapshot (`2026-07-10`, 682 clauses / 220 articles) unless newer versions are promoted through `data/staging/`; external decrees/circulars outside promoted snapshots are not covered.
- **Calculators:** Deterministic calculator rules are intentionally scoped to **Articles 20, 25, 26, and 35**.
- **Document parsing:** Scan-only PDFs fail closed as `NEEDS_OCR` with `ocr_attempted=False`; silent OCR is prohibited.
- **CPU latency & provider dependency:** Live Agent turns depend on external LLM API credentials and run on CPU-only Docker (`p50=15.89s`, `p95=49.82s` measured on `v1.2` `gemini-3.1-flash-lite`); GPU Docker is not claimed.
- **`v1.1` live CaseIntake:** Candidate issue F1 (`0.9545`) and recall (`1.0`) pass `gemini-3.1-flash-lite` holdout gates, while strict normalized-tuple extraction metrics (`overall_fact_f1=0.4444`) fall below locked targets and are reported candidly without threshold relaxation.

Licensed under the [MIT License](LICENSE). Source legal text attribution is recorded in `data/raw/source_metadata.json`.
