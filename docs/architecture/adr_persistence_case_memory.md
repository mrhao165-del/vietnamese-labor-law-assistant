# ADR: SQLAlchemy 2.0 Core, Alembic Migrations, and Structured Case Memory

## Status

Accepted (as of `2026-12-07`, anchored to base commit `f74fb5237d9928d78e590fd4db0d2d1c91705520`).

## Context

- Through `v1.2`, [conversation_repository.py](../../src/vietnamese_labor_law_assistant/api/conversation_repository.py) initialized SQLite directly via `CREATE TABLE IF NOT EXISTS` for three tables (`conversations`, `messages`, `feedback`). There was no schema migration history, rollback path, or relational Case Memory model.
- Starting in `v1.3` (Weeks 9–12), `CASE_ANALYSIS` requires durable, auditable state spanning multiple turns, conversations, and restarts: explicit conflict tracking across sources (`USER_MESSAGE`, future `USER_DOCUMENT`), append-only fact revisions, issue snapshots, analysis runs, timeline events (`Week 10`), and document metadata (`Week 11`).
- Upgrading existing `v1.0` SQLite databases must preserve all historical `conversations`, `messages`, and `feedback` without losing data or failing on pre-existing tables.
- Per [rules_and_governance.md](../decision_support/rules_and_governance.md) §5.4, adding `sqlalchemy` and `alembic` changes `uv.lock`, whose `v1.0` SHA-256 is referenced in [final_release_manifest.json](../../evaluation/results/week12/final_release_manifest.json). Historical `v1.0` manifests must remain byte-for-byte untouched.

## Decision

1. **SQLAlchemy 2.0 Core + Alembic (`api/db_schema.py`, `alembic/`):**
   - Adopt schema-centric SQLAlchemy 2.0 Core (`METADATA`) rather than heavy ORM state tracking, preserving explicit SQL control and `NullPool` handle release semantics on Windows/SQLite.
   - Configure Alembic with `render_as_batch=True` and `PRAGMA foreign_keys = ON`.
   - Maintain a strict two-step baseline chain:
     - `0001_baseline_v1_0_conversations`: validates existing `v1.0` tables (fail-closed if corrupted) or creates them cleanly on fresh SQLite files.
     - `0002_case_memory_tables`: adds the 7 Case Memory tables (`cases`, `case_conversations`, `case_fact_revisions`, `case_analysis_runs`, `case_issue_snapshots`, `case_events`, `case_documents`) with `ON DELETE CASCADE` and the SQLite `BEFORE UPDATE` abort trigger `trg_case_fact_revisions_append_only`.
2. **Pure Domain Merge & Conflict Policy (`decision_support/case_merge.py`):**
   - Isolate append-only revision transitions, collision-safe `CF-MEM-####` minting, cross-source corroboration (`CORROBORATED`), non-overwriting conflict grouping (`DISPUTED` + `conflict_group_id`), explicit corrections, and multi-turn `CaseIntakeResult` projection in pure Python/Pydantic without database imports.
   - Preserve `decision_support/enums.py` (`VerificationStatus = {"UNVERIFIED"}`, `SourceType = {"USER_MESSAGE"}`) so LLM intake contracts cannot self-promote verification status or spoof uploaded documents.
   - Enforce pure append-only writes at both domain and SQLite levels: conflicts append a companion `DISPUTED` revision for the prior active revision rather than executing in-place `UPDATE`s; self-FK `supersedes_revision_id` uses `ON DELETE CASCADE` so `DELETE FROM cases` cascades cleanly without triggering `BEFORE UPDATE`.
3. **Separate `case_id` from `conversation_id` & Isolate LangGraph Runtime State:**
   - `case_conversations` permits resuming one legal case across multiple conversations and server restarts.
   - Database Case Memory is the audited application state; any future LangGraph checkpointer remains strictly limited to execution state and is never treated as legal provenance memory.
4. **Thin Adapters, Provenance Isolation, and Profile Ownership Guard:**
   - `api/case_repository.py` and `api/case_routes.py` remain thin persistence/HTTP adapters over `db_schema.py` and `case_merge.py`.
   - `BundleCaseGuardrailRunner` and `CaseGraph` preserve per-reference `source_texts_by_ref` mappings across turns so multi-turn resumption never matches Turn-1 spans against Turn-2 text (`FACT_SOURCE_TEXT_MISMATCH`).
   - `common/settings.py` adds `deployment_profile: Literal["local", "public"] = "local"`; `CaseRepository` enforces mandatory `owner_id` ownership isolation when running in `public` mode and exposes `AttachmentCleanupHook` (`api/case_models.py`) triggered only after transaction commit on `delete_case`.
5. **Lockfile Supersession Manifest (`docs/releases/v1_3_lockfile_manifest.json`):**
   - Preserve `evaluation/results/week12/{release_manifest,final_release_manifest}.json` unchanged byte-for-byte.
   - Authorize `uv.lock` supersession via `docs/releases/v1_3_lockfile_manifest.json` checking both `supersedes_sha256` against the `v1.0` digest and exact `active_sha256` against the on-disk `uv.lock`, while rejecting any supersession outside the allowlist (`{"uv.lock"}`) and supporting `--strict-v1-lockfiles`.

## Alternatives Considered

- **Retain raw `sqlite3` `CREATE TABLE IF NOT EXISTS` scripts without Alembic:** Rejected because multi-table schema evolution across Weeks 9–12 lacks versioned migrations, batch SQLite `ALTER TABLE` support, and rollback discipline.
- **In-place `UPDATE` on `case_fact_revisions` when conflicts arise:** Rejected because mutating existing rows erases audit trail state transitions. Pure append-only companions enforced by a database trigger make revision tampering structurally fail.
- **Modify historical `final_release_manifest.json` directly for `uv.lock`:** Rejected because it violates protected historical artifact immutability (`rules_and_governance.md` §5.4).

## Safety, Failure Semantics & Non-goals

- Corrupted `v1.0` schemas missing required columns fail closed (`DatabaseMigrationError`) instead of silently skipping or dropping data.
- `delete_case` commits cascading DB deletions (`0` orphans verified by `count_orphans()`) before invoking `AttachmentCleanupHook`, preventing storage loss on DB rollback.
- **Non-goals for Week 9:** Does not alter the `220/220` `DIRECT_QA` contract (`AgentService`), frontend UI components (Week 10/12), `LegalTimeline` date-precision inference (`Week 10`), `document_analysis/` file upload parsing (`Week 11`), or canonical `v1.0` corpus chunks (`data/processed/`).

## Verification & Rollback Plan

- **Verification:** Offline unit tests (`tests/unit/decision_support/test_case_merge.py`, `tests/unit/api/test_{db_schema,case_models,case_repository,case_routes}.py`, `tests/unit/evaluation/test_case_memory.py`, extended `test_frozen_evidence.py`, `test_week12_portfolio.py`, `test_case_guardrail_runner.py`, `test_case_graph.py`), real SQLite/Alembic CLI & HTTP restart/resume integration suite (`tests/integration/test_db_migrations.py`), deterministic 16-case Week 9 verifier (`scripts/verify_v1_3_week9_case_memory.py`), canonical `run_project_quality_gate.py`, and full `v1.0–v1.2` regression suite.
- **Rollback Plan:** Execute `uv run alembic downgrade 0001_baseline_v1_0_conversations` (via `downgrade_database()`) to drop the Case Memory trigger and 7 Case Memory tables while leaving `conversations`, `messages`, and `feedback` data intact.
