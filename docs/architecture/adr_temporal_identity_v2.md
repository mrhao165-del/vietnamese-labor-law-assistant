# ADR: Legal Corpus Identity v2 & Append-Only Staging Promotion (`v2.0` Blocker #1)

## Status
Accepted (as of 2026-12-07, commit `968c96b`)

## Context
- `v1.0.0` `ingestion/identifiers.py:build_chunk_id()` hashes `document_id|article|clause|point|segment_index|chunk_type`. Two versions of the same document containing the same coordinate (for example Article 35 Clause 1 before and after an amendment) generate identical `ll_<32hex>` `chunk_id`s, which causes `build_qdrant_point_id()` (UUIDv5 over `chunk_id`) in `retrieval/qdrant_store.py` to overwrite the prior version on upsert.
- `data/raw/source_metadata.json` for the frozen `v1.0` snapshot (`labor_law@snapshot-2026-07-10`, 682 chunks / 220 articles) omits official `document_number`, `authority`, and `effective_date`, so "current law" temporal resolution must stay disabled for under-specified legacy snapshots.
- Protected `v1.0` artefacts (`data/raw/*`, `data/processed/labor_law_*.jsonl`, SHA-256 checksums in `final_release_manifest.json`) and locked retrieval configuration `R2_H2_C10_O5_L512_B1` must remain 100% unchanged.

## Decision
- Model Legal Corpus Identity v2 inside bounded area `src/vietnamese_labor_law_assistant/ingestion/` using 5 immutable Pydantic entities (`extra="forbid"`, `frozen=True`):
  1. `LegalDocument` (`document_registry.py`): lineage identity (`document_id`, `document_number`, `title`, `authority`, `document_type`, `jurisdiction`, `aliases`).
  2. `LegalDocumentVersion` (`document_registry.py`): version-specific metadata (`document_version_id`, `promulgated_at`, `effective_from`, `effective_to`, `consolidated_at`, `status`, `source_file_sha256`, `content_sha256`, `review_status`, `manual_review_evidence_sha256`, `legacy_snapshot`, `supersedes_version_id`).
  3. `LegalProvision` (`provision_registry.py`): version-independent coordinate identity `provision_id = llp_<sha256(document_id|article_number|clause_number|point_label)[:24]>`.
  4. `LegalProvisionVersion` (`provision_registry.py`): immutable version snapshot `provision_version_id = llpv_<sha256(document_version_id|provision_id)[:32]>` with `valid_from`, `valid_to`, `content_sha256`, `amended_by`, and `supersedes`.
  5. `VersionedLegalChunk` (`provision_registry.py`): version-specific chunk ID `chunk_id = llv2_<sha256(document_version_id|provision_version_id|segment_index|chunk_type)[:32]>` plus optional `legacy_chunk_id` (`ll_*`).
- Preserve `v1.0` backward compatibility by registering the frozen 2026-07-10 snapshot as legacy alias `labor_law@snapshot-2026-07-10` with all 682 `ll_*` `legacy_chunk_id` entries mapped bijectively to deterministic `llv2_*` chunks, without editing or rewriting any `v1.0` JSONL or manifest bytes, and keeping `is_current_law_resolution_eligible == False` when `document_number`, `authority`, `effective_from`, or `APPROVED` review is absent.
- Enforce fail-closed staging and promotion (`ingestion/versioning.py` + `data/staging/`): every new legal source enters `data/staging/<import_id>/` (non-canonical), runs deterministic DOCX parse, structural validation (`validate_ingestion`), collision check, lineage diff + rule checksum impact (`RuleChecksumBinding`), and non-AI timezone-aware human review CSV validation before append-only promotion (`promote_staged_import`) into a canonical v2 store (`documents.jsonl`, `document_versions.jsonl`, `provisions.jsonl`, `provision_versions.jsonl`, `chunks.jsonl`, `registry_manifest.json`).
- Preserve strict acyclic dependency boundaries per [repository_structure.md](repository_structure.md): `ingestion/` imports only Python stdlib, `pydantic`, `python-docx`, and internal `ingestion/` modules — never `retrieval`, `calculator`, `decision_support`, `evaluation`, `api`, `agent`, `document_analysis`, `qdrant_client`, or `openai`. Rule checksum impact checks use dependency inversion via `RuleChecksumBinding` supplied by callers.

## Alternatives Considered
- Mutating or re-hashing the 682 chunks in `data/processed/labor_law_clauses.jsonl`: rejected because it breaks `v1.0` SHA-256 evidence in `final_release_manifest.json` and `citation_registry` provenance.
- Allowing direct ingestion imports into Qdrant/BM25S before Temporal Retrieval and SourceResolver land: rejected per [spec_phase_d_v2_0_temporal_corpus_and_hardening.md](../decision_support/spec_phase_d_v2_0_temporal_corpus_and_hardening.md) and [data_governance_policy.md](../decision_support/data_governance_policy.md) (Blocker #1 must land before Blocker #2/#3 in Week 14).

## Safety, Failure Semantics & Non-goals
- Unreviewed sources (`PENDING` / `REJECTED` / missing CSV / AI or machine reviewer / non-independent `project author` role), `FAIL` validation reports, tampered `source.docx` SHA-256 digests, incomplete current-law metadata when required, duplicate `document_version_id`, and `chunk_id` / `legacy_chunk_id` collisions fail closed with typed `DocumentRegistryError`, `ProvisionRegistryError`, or `StagingPromotionError` without mutating the canonical registry (`unreviewed_source_in_canonical_count == 0`).
- **Non-goals for Week 13:** No multi-version import into production Qdrant or BM25S indexes, no `SourceResolver` or `RuleResolver` runtime integration (Week 14), no HTTP upload/admin routes for legal ingestion, and no new Python/Node dependencies.

## Verification & Rollback Plan
- Offline 20-case Week 13 benchmark (`data/evaluation/decision_support/v2_0/week13_corpus_identity_cases.jsonl`, `scripts/verify_v2_0_week13_corpus_identity.py`), Qdrant `:memory:` UUIDv5 non-overwrite integration test, unit tests under `tests/unit/ingestion/`, full `run_project_quality_gate.py`, `validate_frozen_evidence_bytes.py`, `validate_week12_release.py`, and `scan_protected_diff.py`.
- Rollback: Week 13 keeps `build_chunk_id()` and all `v1.0` files untouched and git-ignores runtime staging/v2 artefacts; reverting Week 13 removes only additive v2 identity modules/tests without affecting any `v1.0–v1.3` workflow.
