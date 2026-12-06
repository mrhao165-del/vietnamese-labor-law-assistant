# ADR: Guardrail v2 Provenance Architecture & Bounded Verification Registry

## Status

Accepted (as of `2026-12-06`, based on commit `855098c` on branch `feature/v1.2-week7-guardrail-v2`).

## Context

- The `v1.0` claim-level guardrail (`guardrails/service.py`, `CitationGuardrailService`) verifies flat statutory claims (`AtomicClaim` against retrieved `EvidenceContext` and `CanonicalSourceRegistry`) across three deterministic/semantic layers with locked thresholds `lower_threshold=0.35` and `high_threshold=0.75`.
- Starting in `v1.2` (`CASE_ANALYSIS`), answers and structured case summaries combine six distinct claim types: user assertions (`FACT`), retrieved statutory rules (`LEGAL`), deterministic MCP arithmetic (`CALCULATION`), deterministic rule application outcomes (`APPLICATION`), conditional options (`OPTION`), and bounded recommendations (`RECOMMENDATION`).
- Verifying all six types through a single statutory text-similarity threshold would allow dangerous conflation across trust boundaries (e.g., citing user assertions or unverified contract clauses as canonical statute, overclaiming conditional/external-regulation outcomes as unconditional rulings, or releasing unsupported `LegalApplication` conclusions).
- Preserving `v1.0` constraints requires keeping every existing Week 10 `guardrails/` module untouched (`enums.py`, `models.py`, `policy.py`, `service.py`, `citation_parser.py`, `judge.py`, `similarity.py`, `source_registry.py`), preserving `0.35 / 0.75` semantic thresholds, avoiding circular imports between `guardrails/` and `decision_support/`, and keeping `api/dependencies.py` unchanged until Week 8 UI & Options completion.

## Decision

1. **Six Closed Claim Kinds (`guardrails/claim_kinds.py`):**
   - `ClaimKind`: `FACT | LEGAL | CALCULATION | APPLICATION | OPTION | RECOMMENDATION`.
   - `TypedClaim`: typed verification unit carrying `claim_id`, `kind`, `text` (`<= 1200` chars matching `AtomicClaim`), typed `provenance_refs`, optional `claimed_strength`, `option_id`, `action_category`, `has_condition`/`has_risks`/`has_assumptions`, `parse_inline_references`, and `target_article_number`.
   - New diagnostic reasons live in `GuardrailV2ReasonCode`, leaving `v1.0` `ReasonCode` completely unchanged.
2. **Discriminated Union of Five Provenance References & Four Trust Domains (`guardrails/provenance.py`):**
   - `ProvenanceTrustDomain`: `UNTRUSTED_USER`, `TRUSTED_CANONICAL_LAW`, `DETERMINISTIC_TOOL`, `DETERMINISTIC_RULE`.
   - `ProvenanceRef` union (`ref_type` discriminator):
     - `UserMessageRef` (`"user_message"` -> `UNTRUSTED_USER`)
     - `UserDocumentRef` (`"user_document"` -> `UNTRUSTED_USER`, future `v1.3` document boundary)
     - `CanonicalLawRef` (`"canonical_law"` -> `TRUSTED_CANONICAL_LAW`, 64-hex lowercase `content_sha256` pinned)
     - `CalculatorRef` (`"calculator"` -> `DETERMINISTIC_TOOL`)
     - `DecisionRuleRef` (`"decision_rule"` -> `DETERMINISTIC_RULE`)
3. **Acyclic Snapshot Context & Read-Only Boundary (`guardrails/verifier_registry.py`):**
   - Per `docs/decision_support/rules_and_governance.md`, `decision_support/` is permitted to import `guardrails/` types (`TypedClaim`, `ProvenanceRef`), whereas **`guardrails/` must NEVER import `decision_support/`**, `agent/`, `api/`, `mcp_clients/`, or `mcp_servers/`.
   - `guardrails/verifier_registry.py` therefore defines read-only snapshot models (`FactSourceRecord`, `DocumentSourceRecord`, `CalculatorCallRecord`, `LegalApplicationRecord`, `DecisionOptionRecord`, `GuardrailV2Context`) populated by thin adapters (`agent/case_guardrail_runner.py`).
4. **Verifier Registry & Unchanged `CitationGuardrailService` Adapter (`guardrails/verifier_registry.py`, `guardrails/decision_support.py`):**
   - `LegalCitationClaimVerifier` wraps an existing `CitationGuardrailService` instance without modifying it, rejects lowered thresholds (`< 0.35 / < 0.75`), forbids cross-domain `UserMessageRef`/`UserDocumentRef` references, verifies `CanonicalLawRef` SHA-256 and coordinates against `CanonicalSourceRegistry`, and delegates citation/numeric/semantic scoring to `CitationGuardrailService.verify()`.
   - Dedicated verifiers enforce `FactClaimVerifier`, `CalculationClaimVerifier`, `ApplicationClaimVerifier`, `OptionClaimVerifier`, and `RecommendationClaimVerifier`.
   - `DecisionSupportGuardrailService` aggregates status fail-closed (`UNSUPPORTED > INSUFFICIENT_CONTEXT > PARTIALLY_SUPPORTED > SUPPORTED`), rejects duplicate `claim_id`s, guarantees `unsupported_application_claim_released == 0`, and exposes deterministic release modes (`FILTER_VERIFIED_ONLY` default, `BLOCK_ALL_ON_CRITICAL_UNSUPPORTED`).
5. **Zero-LLM Deterministic Narrative Builder & Optional `CaseGraph` Hook:**
   - `decision_support/narrative.py` projects verified `(facts, calculator_outputs, retrieved_chunks, legal_applications)` into `TypedClaim`s with `0` LLM calls (`CaseNarrativeGenerator` Protocol).
   - `agent/case_guardrail_runner.py` (`BundleCaseGuardrailRunner`) adapts `CaseEvidenceBundle` + `CaseRuleEvaluationResult` into `DecisionSupportGuardrailService`, wired optionally into `agent/case_graph.py` (`guardrail_runner=None`) while preserving all five prohibited substring boundaries in `case_graph.py` (`AgentService`, `Mcp`, `retrieval`, `calculator`, `DecisionRule`).

## Alternatives Considered

- **Method A — Modify `CitationGuardrailService` and `AtomicClaim` directly:** Rejected because any schema or verification branch change in `guardrails/service.py` or `models.py` risks regressing `v1.0` `DIRECT_QA` and Week 10 citation benchmarks.
- **Method B — Allow `guardrails/` to import `decision_support/` contracts (`CaseFact`, `LegalApplication`):** Rejected because Week 7 `decision_support/narrative.py` and Week 8 `decision_support/options.py` already import `guardrails` provenance/claim types, which would create a circular module dependency.
- **Method C — Verify multi-kind claims primarily via an LLM judge:** Rejected because it violates deterministic offline verifiability, adds CPU latency budget pressure, and cannot guarantee `unsupported_application_claim_released == 0`.

## Safety, Failure Semantics & Non-goals

- Every verifier execution inside `ClaimVerifierRegistry.verify_claim()` is wrapped so unexpected exceptions fail closed (`UNSUPPORTED`, `INTERNAL_VERIFIER_ERROR`) without exposing raw exception text or internal paths in `GuardrailV2Result`.
- `UNVERIFIED` user/document facts remain explicitly conditional (`CONDITIONAL_SUPPORTED` at strongest) and can never be promoted as legally verified fact.
- **Non-goals for Week 7:** Does not implement document upload / OCR (`v1.3` Week 11), `DecisionOption` / `what_if.py` generation (Week 8), live `OpenAIStructuredCaseNarrativeGenerator`, frontend `v1.2` UI panels (Week 8), or enabling `evidence_executor`/`rule_runner`/`guardrail_runner` in `api/dependencies.py` (Week 8).

## Verification & Rollback Plan

- **Verification:** Offline unit tests (`tests/unit/guardrails/`, `tests/unit/decision_support/test_narrative.py`, `tests/unit/agent/test_case_guardrail_runner.py`, `tests/unit/evaluation/test_case_guardrail_v2.py`), AST dependency-direction assertions, real stdio MCP end-to-end tests (`tests/integration/decision_support/test_week7_guardrail_v2_execution.py`), 36-case verifier `scripts/verify_v1_2_week7_guardrail_v2.py`, canonical `run_project_quality_gate.py`, and read-only Week 4–6 / Week 10 / Week 12 / protected-diff guards.
- **Rollback Plan:** All Week 7 additions live in new modules/files plus an additive optional `guardrail_runner=None` hook on `CaseGraph`. Disabling `guardrail_runner` (default `None`) or reverting the Week 7 commit cleanly restores Week 6 behavior without DB migrations or lockfile changes.
