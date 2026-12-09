# Release `v1.2` Decision-Support Evaluation Datasets (Frozen)

This directory contains **100** frozen, independently human-validated Release `v1.2` evaluation cases spanning Weeks 5–8:

- `week5_evidence_plan_cases.jsonl` (**12** cases): deterministic `EvidencePlan`, coalescing, budget limits, and adversarial tool blocking.
- `week6_decision_rules_cases.jsonl` (**24** cases): all 16 `REVIEWED_ACTIVE` Article 20/35 rules, zero-LLM rule application, anti-leakage, and `v2.0` source compatibility.
- `week7_guardrail_v2_cases.jsonl` (**36** cases): all 6 `ClaimKind`s, 5 `ProvenanceRef` domains, SHA-256 checks, and fail-closed `APPLICATION` release guarantees.
- `week8_options_whatif_cases.jsonl` (**28** cases): all 16 option templates, Controlled What-If overrides, and adversarial overclaim rejection.

## Governance & Review Separation

- `v1_2_ai_pre_review_packet.csv`: **AI-assisted canonical cross-check only** verifying canonical `chunk_id` membership, `content_sha256`, and `DecisionRule` references (`80` clean canonical checks + `20` expected adversarial negative fixtures, `flagged_cases=0`). Per [review_policy.py](../../../../src/vietnamese_labor_law_assistant/evaluation/review_policy.py) and [data_governance_policy.md](../../../../docs/decision_support/data_governance_policy.md), this is **not** independent human review.
- `v1_2_independent_review_packet.csv`: **Independent human-reviewed worksheet** (`100` rows signed by `Trần Phú Hào` as `External independent human reviewer (Law student)`: **`86 PASS`**, **`14 CORRECTED`**, **`0 NEEDS_DISCUSSION`**, **`0 REJECTED`**). Per `review_policy.py`, `independent_valid_rows == 100` and `project_author_rows == 0`. Following live Docker/browser E2E smoke completion, all JSONL datasets were frozen (`frozen_final=true`, `human_validated=true`, `review_status=FROZEN_FINAL_INDEPENDENT_HUMAN_VALIDATED`) with bundle `dataset_sha256` (`cc7a058da5570df773f5540d0aca64488256312029e04a08bd079d07d0382b2f`) recorded in [thresholds_registry.json](../../../../docs/decision_support/thresholds_registry.json).
- `metadata.json`: Tracks bundle hashes, cross-check summary, `review_packet_summary`, `frozen_final=true`, `human_validated=true`, and `dataset_sha256`.

### Pre-Revision Git Archive & Applied Corrections
- **Pre-revision immutable Git archive commit:** `3ef8468` (`3ef8468aa9e67524d5cdbcf0ed7d6ab01371b384`).
- `week5_evidence_plan_cases.jsonl`: applied `1` `CORRECTED` revision (`dsep-005` missing facts consistency; SHA-256 `7c8dc77e1c839d36...` -> `6ae4c949468ab53c...`).
- `week7_guardrail_v2_cases.jsonl`: applied `13` `CORRECTED` revisions (`dsgv2-006`, `008`, `009`, `010`, `014`, `016`, `017`, `024`, `026`, `027`, `028`, `032`, `035`; SHA-256 `6d253f8d093fa8d5...` -> `81d3289ac2bcef18...`).
- `week6_decision_rules_cases.jsonl` (`f31568f588684a3a...`) and `week8_options_whatif_cases.jsonl` (`b23c5d14ff8384d4...`) remain byte-identical.

All `v1.2` holdout cases and canonical bundle checksums are frozen inside [thresholds_registry.json](../../../../docs/decision_support/thresholds_registry.json); do not alter frozen holdout records or `LOCKED` thresholds retroactively.
