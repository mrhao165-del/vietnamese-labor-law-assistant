# Release `v2.0` Go / No-Go Checklist (Phase D: Weeks 13–16)

> **Release Readiness Status:** `RELEASE_READY_FROZEN`
> **Commit Base Lock (`releases.v2_0`):** `968c96badf2c787d0fa72ff7a1fba5e32fe4ef36`
> **Dependency Policy (`v2.0`):** `0` new dependencies added; inherits [v1_3_lockfile_manifest.json](v1_3_lockfile_manifest.json) and [final_release_manifest.json](../../evaluation/results/week12/final_release_manifest.json).

---

## 1. Pre-Registered Threshold Gates (`releases.v2_0` — 13/13 `LOCKED` Offline PASS)

| Week | Metric / Gate | Rule | Status | Verification Artefact |
|---|---|---|---|---|
| W13 | `v1_0_snapshot_682_chunks_unchanged` | `== 1.0` | `PASS (1.0)` | [week13_corpus_identity_verification.json](../../evaluation/results/decision_support/v2_0/week13_corpus_identity_verification.json) |
| W13 | `version_chunk_id_collision_count` | `== 0` | `PASS (0)` | [week13_corpus_identity_verification.json](../../evaluation/results/decision_support/v2_0/week13_corpus_identity_verification.json) |
| W13 | `unreviewed_source_in_canonical_count` | `== 0` | `PASS (0)` | [week13_corpus_identity_verification.json](../../evaluation/results/decision_support/v2_0/week13_corpus_identity_verification.json) |
| W14 | `source_resolver_document_accuracy` | `>= 0.98` | `PASS (1.0)` | [week14_temporal_retrieval_verification.json](../../evaluation/results/decision_support/v2_0/week14_temporal_retrieval_verification.json) |
| W14 | `temporal_provision_version_accuracy` | `>= 0.98` | `PASS (1.0)` | [week14_temporal_retrieval_verification.json](../../evaluation/results/decision_support/v2_0/week14_temporal_retrieval_verification.json) |
| W14 | `superseded_effective_mixing_count` | `== 0` | `PASS (0)` | [week14_temporal_retrieval_verification.json](../../evaluation/results/decision_support/v2_0/week14_temporal_retrieval_verification.json) |
| W14 | `dense_sparse_temporal_filter_parity` | `== 1.0` | `PASS (1.0)` | [week14_temporal_retrieval_verification.json](../../evaluation/results/decision_support/v2_0/week14_temporal_retrieval_verification.json) |
| W14 | `rule_source_version_mismatch_released` | `== 0` | `PASS (0)` | [week14_temporal_retrieval_verification.json](../../evaluation/results/decision_support/v2_0/week14_temporal_retrieval_verification.json) |
| W15 | `backup_restore_drill_pass` | `== 1.0` | `PASS (1.0)` | [week15_hardening_verification.json](../../evaluation/results/decision_support/v2_0/week15_hardening_verification.json) |
| W15 | `public_profile_ownership_isolation_pass` | `== 1.0` | `PASS (1.0)` | [week15_hardening_verification.json](../../evaluation/results/decision_support/v2_0/week15_hardening_verification.json) |
| W15 | `cpu_load_test_safety_policy_violations` | `== 0` | `PASS (0)` | [week15_hardening_verification.json](../../evaluation/results/decision_support/v2_0/week15_hardening_verification.json) |
| W16 | `adversarial_security_suite_pass_rate` | `== 1.0` | `PASS (1.0)` | [week16_adversarial_security_verification.json](../../evaluation/results/decision_support/v2_0/week16_adversarial_security_verification.json) |
| W16 | `waived_known_blockers_via_evidence_edit` | `== 0` | `PASS (0)` | [week16_adversarial_security_verification.json](../../evaluation/results/decision_support/v2_0/week16_adversarial_security_verification.json) |

---

## 2. Architecture, Security & Regression Checklist

- [x] **ADRs & MCP Spike:** [adr_temporal_identity_v2.md](../architecture/adr_temporal_identity_v2.md) (`Blocker #1`) and [mcp_compatibility_spike.md](../architecture/mcp_compatibility_spike.md) (Spec `2026-07-28` deferred post-`v2.0`, `mcp>=1.28.1,<2` retained cleanly).
- [x] **Operational Runbooks:** [backup_restore.md](../operations/backup_restore.md), [index_rebuild_and_checksums.md](../operations/index_rebuild_and_checksums.md), [deployment_profiles.md](../operations/deployment_profiles.md).
- [x] **Historical `v1.0` Protection & Regressions:** `validate_frozen_evidence_bytes.py` (`checked=36 failed=0`), `220/220` canonical article lookup coverage, Week 9 agent offline contract (`40/40`), Week 10 guardrail (`40/40`, `37/37` provenance), Week 12 portfolio/release validation PASS.
- [x] **Phase `v1.1–v1.3` Offline Regressions:** `v1.1` workflow PASS, `v1.2` (`18/18` offline + historical `3/3` live CPU LLM PASS), `v1.3` (`17/17` offline PASS across `102/102` draft cases).
- [x] **Frontend & Infrastructure Checks:** `npm run typecheck`, `npm run lint`, `npm test` (`12/12`), `npm run build`, `npm audit --omit=dev --audit-level=high` (`0` vulnerabilities), and `docker compose --env-file .env.example config --quiet`.
- [x] **Artefact Manifest & Checksums:** [v2_0_release_summary.json](../../evaluation/results/decision_support/v2_0/v2_0_release_summary.json), [v2_0_latency_cost_report.json](../../evaluation/results/decision_support/v2_0/v2_0_latency_cost_report.json), [v2_0_checksums.json](../../evaluation/results/decision_support/v2_0/v2_0_checksums.json), [v2_0_manifest.json](v2_0_manifest.json), and [v2_0_release_notes.md](v2_0_release_notes.md).
- [x] **External Independent Human Review Recorded & Holdouts Frozen (`frozen_final: true`):** External independent human review signed by `Trần Phú Hào` (`External independent human reviewer (Law student)`) is recorded across [v2_0_independent_review_packet.csv](../../evaluation/review/v2_0_independent_review_packet.csv) (`126` rows: `116 PASS`, `10 CORRECTED` [all 8 originally flagged items + `v2id-013` & `v2sec-015` applied and verified], `0 NEEDS_DISCUSSION`, `0 REJECTED`; `independent_valid_rows=126`, `project_author_rows=0`) as well as the `v1.1–v1.3` draft review packets under [review_policy.py](../../src/vietnamese_labor_law_assistant/evaluation/review_policy.py). Following live Docker/browser E2E smoke completion, all `v1.1–v2.0` holdout datasets were frozen (`frozen_final: true`) with canonical bundle `dataset_sha256` recorded in [thresholds_registry.json](../decision_support/thresholds_registry.json) (`v2_0`: `31580f4a007f28fcda85f7fa417f9d9afaac202827af9d630e491ec9545c1cc5`).
- [x] **Live Docker / Browser E2E Smoke:** Verified live against the running CPU Docker Compose stack (`http://127.0.0.1:8080/`) across Week 11 HTTP smoke ([live_week11_smoke.json](../../evaluation/results/decision_support/v2_0/live_week11_smoke.json), `11/11` PASS), 4-flow `v2.0` live Docker HTTP E2E ([v2_0_live_docker_e2e_smoke.json](../../evaluation/results/decision_support/v2_0/v2_0_live_docker_e2e_smoke.json), `5/5` PASS), and real Chromium headless Edge E2E across all 4 core UI flows & delete cleanup with 0 JS/console errors ([v2_0_live_browser_e2e.json](../../evaluation/results/decision_support/v2_0/v2_0_live_browser_e2e.json), `all_passed: true`).
