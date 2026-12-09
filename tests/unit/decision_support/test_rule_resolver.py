from __future__ import annotations

from datetime import date

from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.provenance import (
    CompatibilityFailureCode,
    ProvisionVersionSnapshot,
)
from vietnamese_labor_law_assistant.decision_support.rule_resolver import DecisionRuleResolver
from vietnamese_labor_law_assistant.decision_support.rules import (
    DEFAULT_DOCUMENT_ID,
    DEFAULT_DOCUMENT_VERSION_ID,
    SHA256_ARTICLE_20_CLAUSE_1,
    default_decision_rule_registry,
)
from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService


def test_decision_rule_resolver_syncs_and_rejects_stale_or_drifted_provisions() -> None:
    svc = DecisionSupportRuleService(verify_provenance_on_init=False)
    snap_20 = ProvisionVersionSnapshot(
        provision_version_id="llpv_20_1",
        document_id=DEFAULT_DOCUMENT_ID,
        document_version_id=DEFAULT_DOCUMENT_VERSION_ID,
        article_number=20,
        clause_number=1,
        point_labels=("a", "b"),
        source_chunk_id="ll_d0c5f537983c0aad635529f412e426f5",
        content_sha256=SHA256_ARTICLE_20_CLAUSE_1,
        valid_from=date(2021, 1, 1),
        valid_to=date(2027, 1, 1),
        status="EFFECTIVE",
    )

    ok_res = svc.resolve_rules_for_issue(
        IssueCode.CONTRACT_TERM,
        as_of_date=date(2026, 7, 10),
        active_provisions=(snap_20,),
    )
    assert ok_res.resolved is True
    assert ok_res.error_code is None
    assert len(ok_res.compatible_rules) == 4

    # Strict v2.0 mode requires explicit provision_version_id on rules
    strict_fail = svc.resolve_rules_for_issue(
        IssueCode.CONTRACT_TERM,
        as_of_date=date(2026, 7, 10),
        active_provisions=(snap_20,),
        require_explicit_provision_version_id=True,
    )
    assert strict_fail.resolved is False
    assert strict_fail.error_code == "RULE_VERSION_UNAVAILABLE"
    assert CompatibilityFailureCode.PROVISION_VERSION_MISMATCH in strict_fail.failure_codes

    # DRAFT or expired snapshots never become compatible rules
    expired_res = svc.resolve_rules_for_issue(
        IssueCode.CONTRACT_TERM,
        as_of_date=date(2027, 6, 1),
        active_provisions=(snap_20,),
    )
    assert expired_res.resolved is False
    assert expired_res.error_code == "RULE_VERSION_UNAVAILABLE"

    draft_res = svc.resolve_rules_for_issue(
        IssueCode.CONTRACT_TERM,
        as_of_date=date(2026, 7, 10),
        active_provisions=(snap_20.model_copy(update={"status": "DRAFT"}),),
    )
    assert draft_res.resolved is False
    assert draft_res.error_code == "RULE_VERSION_UNAVAILABLE"

    resolver = DecisionRuleResolver(default_decision_rule_registry())
    missing_rule, missing_verdict = resolver.resolve_single_rule(
        "DS_NONEXISTENT_RULE",
        as_of_date=date(2026, 7, 10),
        active_provisions=(snap_20,),
    )
    assert missing_rule is None
    assert missing_verdict.error_code == "RULE_VERSION_UNAVAILABLE"
