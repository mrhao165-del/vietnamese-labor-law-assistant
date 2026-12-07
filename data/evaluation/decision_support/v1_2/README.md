# Release `v1.2` Decision-Support Evaluation Datasets (Draft)

This directory contains **100** unfrozen Release `v1.2` evaluation cases spanning Weeks 5–8:

- `week5_evidence_plan_cases.jsonl` (**12** cases): deterministic `EvidencePlan`, coalescing, budget limits, and adversarial tool blocking.
- `week6_decision_rules_cases.jsonl` (**24** cases): all 16 `REVIEWED_ACTIVE` Article 20/35 rules, zero-LLM rule application, anti-leakage, and `v2.0` source compatibility.
- `week7_guardrail_v2_cases.jsonl` (**36** cases): all 6 `ClaimKind`s, 5 `ProvenanceRef` domains, SHA-256 checks, and fail-closed `APPLICATION` release guarantees.
- `week8_options_whatif_cases.jsonl` (**28** cases): all 16 option templates, Controlled What-If overrides, and adversarial overclaim rejection.

## Governance & Review Separation

- `v1_2_ai_pre_review_packet.csv`: **AI-assisted canonical cross-check only** verifying canonical `chunk_id` membership, `content_sha256`, and `DecisionRule` references. Per [review_policy.py](../../../../src/vietnamese_labor_law_assistant/evaluation/review_policy.py) and [data_governance_policy.md](../../../../docs/decision_support/data_governance_policy.md), this is **not** independent human review.
- `v1_2_independent_review_packet.csv`: **Official blank worksheet** (`100` rows, empty `human_decision`, `reviewer_name`, `reviewer_role`, `reviewed_at`, `evidence_note`) awaiting sign-off from an independent human/legal reviewer outside AI and project-author automation.
- `metadata.json`: Tracks draft bundle hashes, cross-check summary, `frozen_final=false`, `human_validated=false`, and `dataset_sha256=null`.

Do **not** populate `dataset_sha256` inside [thresholds_registry.json](../../../../docs/decision_support/thresholds_registry.json) or set `frozen_final=true` until independent human review of all 100 rows is completed and recorded.
