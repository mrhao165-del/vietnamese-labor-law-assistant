# Release Notes — `v2.0` (Phase D: Temporal Multi-Document Corpus Identity, Temporal Retrieval, Rule Sync & Production Hardening)

> **Status:** `RELEASE_READY_FROZEN`
> All **13/13** pre-registered `LOCKED` `releases.v2_0` offline gates pass across **126/126** frozen cases (Weeks 13–16), external independent human review by `Trần Phú Hào` is recorded across [v2_0_independent_review_packet.csv](../../evaluation/review/v2_0_independent_review_packet.csv) (`116 PASS`, `10 CORRECTED`, `0 NEEDS_DISCUSSION`; `independent_valid_rows=126`) and `v1.1–v1.3` packets, `v1.0` protected regressions (`checked=36 failed=0`, `220/220` article lookup, Week 9/10/12), `v1.1–v1.3` regressions, and Frontend checks pass, live Docker Compose + real Chromium headless browser E2E smoke tests PASS (`all_passed: true`), and all `v1.1–v2.0` holdouts are frozen (`frozen_final: true`, `v2_0` `dataset_sha256: 31580f4a007f28fcda85f7fa417f9d9afaac202827af9d630e491ec9545c1cc5`) inside [thresholds_registry.json](../decision_support/thresholds_registry.json).

---

## 1. Corpus Scope & Product Positioning

- **Frozen `v1.0` Baseline Intact:** The canonical Vietnamese Labor Code 2019 snapshot ([labor_law.docx](../../data/raw/labor_law.docx), [labor_law_clauses.jsonl](../../data/processed/labor_law_clauses.jsonl), `682` chunks / `220` articles, snapshot `2026-07-10`), `R2_H2_C10_O5_L512_B1` retrieval configuration, and Guardrail semantic thresholds (`0.35 / 0.75`) are `100%` unchanged (`validate_frozen_evidence_bytes.py`: `checked=36 failed=0`).
- **Temporal & Multi-Document `v2.0` Extensions:** Legal Corpus Identity v2 adds backward-compatible `llv2_*` versioned chunk IDs and a 5-entity canonical registry (`LegalDocument`, `LegalDocumentVersion`, `LegalProvision`, `LegalProvisionVersion`, `VersionedLegalChunk`) gated by a 6-step `data/staging/` promotion workflow (`Blocker #1`), paired with half-open `[effective_from, effective_to)` temporal pre-filtering across Qdrant and BM25S, `SourceResolver` (`AMBIGUOUS_DOCUMENT -> CLARIFICATION_REQUIRED`), and fail-closed `RULE_VERSION_UNAVAILABLE` synchronization (`Blocker #2 & #3`).
- **Non-Legal-Advice Positioning:** This assistant provides source-grounded legal lookup and conditional decision support with unverified user-supplied facts separated from `CANONICAL_LAW`. It is **not** a law firm, does **not** replace licensed Vietnamese legal counsel, and emits the fixed disclaimer alongside fail-closed abstention whenever verified evidence is insufficient.

---

## 2. Deliverables Across Phase D (Weeks 13–16)

1. **Week 13 (`Blocker #1` — Legal Corpus Identity v2 — `3/3` `LOCKED` gates PASS on `20/20` cases):**
   - [adr_temporal_identity_v2.md](../architecture/adr_temporal_identity_v2.md), `ingestion/{identifiers,document_registry,provision_registry,versioning}.py`, and `scripts/stage_legal_document_v2.py`.
2. **Week 14 (`Blocker #2 & #3` — Temporal Retrieval, `SourceResolver` & `RuleResolver` — `5/5` `LOCKED` gates PASS on `40/40` cases):**
   - `retrieval/{temporal,source_resolver,models,filters,qdrant_store,lexical_text,bm25_store,sparse,dense,hybrid,service}.py`, `{calculator,decision_support}/rule_resolver.py`, Guardrail v2 anti-stale-version mixing, `mcp_servers/legal_retrieval`, `mcp_clients/legal_retrieval.py`, and `agent/{service,case_graph}.py`.
3. **Week 15 (Production Hardening, Observability, Public Profile Security & MCP Spike — `3/3` `LOCKED` gates PASS on `30/30` cases):**
   - Sanitized telemetry & redaction (`common/{logging,telemetry}.py`, `scripts/summarize_telemetry_logs.py`), SQLite `WAL`/`NORMAL` + Alembic `0003_conversation_owner_id` + online backup/restore drill (`api/backup_restore.py`, `scripts/backup_restore_drill.py`), stdlib HS256 Bearer JWT + cross-user isolation + sliding-window `429` & async concurrency `503` overload guards (`api/{security,rate_limit}.py`), operational runbooks ([backup_restore.md](../operations/backup_restore.md), [index_rebuild_and_checksums.md](../operations/index_rebuild_and_checksums.md), [deployment_profiles.md](../operations/deployment_profiles.md)), separate [MCP Spec 2026-07-28 compatibility spike](../architecture/mcp_compatibility_spike.md) (deferring SDK migration post-`v2.0`), and CPU load harness (`scripts/load_test_cpu_v2.py`).
4. **Week 16 (Adversarial Security Suite, Cross-Release Regression & Final Release Artefacts — `2/2` `LOCKED` gates PASS on `36/36` cases):**
   - `evaluation/security_and_release_v2.py` across all 6 attack families (direct/indirect prompt injection, fake `SYSTEM:`/role escape, citation spoofing, hostile uploads, path traversal, and stale-version/evidence non-waiver integrity), `evaluation/v2_0_review_packets.py` (`126`-row `v2_0_independent_review_packet.csv` — external independent human review by `Trần Phú Hào` recorded: `116 PASS` / `10 CORRECTED` [all 10 applied & verified] / `0 NEEDS_DISCUSSION`, `independent_valid_rows=126`), [v2_0_release_checklist.md](v2_0_release_checklist.md), [v2_0_manifest.json](v2_0_manifest.json), and `evaluation/results/decision_support/v2_0/v2_0_{release_summary,latency_cost_report,checksums}.json`.

---

## 3. Deployment Profile Summary (`0` New Dependencies)

| Profile | Auth & Ownership | Uploads (`case_documents`) | Rate Limit & Overload Shed | Database |
|---|---|---|---|---|
| **`local`** | Optional JWT / legacy header compat | Enabled (12-layer checks, UUID storage) | `AsyncConcurrencyGuard` (`503`) | SQLite `WAL` (`0003_conversation_owner_id`) |
| **`public`** | Mandatory HS256 Bearer JWT (`>= 32` chars); spoofed `X-Owner-ID` ignored; `/ready` fails `503` if unconfigured | Fail-closed `403 PUBLIC_UPLOAD_DISABLED` unless JWT key, `PUBLIC_RATE_LIMIT_ENABLED=true`, and `DOCUMENT_PUBLIC_UPLOAD_ENABLED=true` | Sliding-window `429 RATE_LIMIT_EXCEEDED` + `AsyncConcurrencyGuard` `503` | SQLite `WAL`, single-worker `uvicorn` |
| **`scale`** | Gateway/IdP OIDC matching `sub` isolation | Same 12-layer checks + isolated volume | Gateway limit + aligned worker semaphore | External PostgreSQL per [deployment_profiles.md](../operations/deployment_profiles.md) |

---

## 4. Verification Summary & Known Limitations

1. **Frozen Holdouts & Independent Review Complete:** External independent human review across `v1.1–v2.0` (`Trần Phú Hào`: `126/126` valid rows in `v2.0`, `0 NEEDS_DISCUSSION`) and post-E2E holdout freeze (`frozen_final: true`, bundle `dataset_sha256: 31580f4a007f28fcda85f7fa417f9d9afaac202827af9d630e491ec9545c1cc5` in [thresholds_registry.json](../decision_support/thresholds_registry.json)) are complete (`RELEASE_READY_FROZEN`, `pending_external_verification: []`).
2. **Live Stack / Browser E2E & LLM Measurements:** Verified live on CPU Docker Compose (`http://127.0.0.1:8080/`) via Week 11 HTTP smoke ([live_week11_smoke.json](../../evaluation/results/decision_support/v2_0/live_week11_smoke.json), `11/11` PASS), 4-flow `v2.0` Docker HTTP E2E ([v2_0_live_docker_e2e_smoke.json](../../evaluation/results/decision_support/v2_0/v2_0_live_docker_e2e_smoke.json), `5/5` PASS), and real Chromium headless Edge E2E ([v2_0_live_browser_e2e.json](../../evaluation/results/decision_support/v2_0/v2_0_live_browser_e2e.json), `all_passed: true`, 0 console/JS errors), alongside concurrent offline CPU load metrics ([v2_0_latency_cost_report.json](../../evaluation/results/decision_support/v2_0/v2_0_latency_cost_report.json)), historical `v1.2` live CPU `gemini-3.1-flash-lite` benchmark ([v1_2_live_cpu_benchmark.json](../../evaluation/results/decision_support/v1_2/v1_2_live_cpu_benchmark.json), `3/3` PASS), and opt-in `v1.1` live CaseIntake runs (see [v1_1_release_notes.md](v1_1_release_notes.md) for strict exact-tuple intake extraction details).
3. **Static Upload Bounds:** Scan-only PDFs fail closed as `NEEDS_OCR` with `ocr_attempted=False`; silent OCR remains prohibited.
