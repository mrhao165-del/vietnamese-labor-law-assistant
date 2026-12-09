from __future__ import annotations

from vietnamese_labor_law_assistant.calculator.provenance import validate_rule_provenance
from vietnamese_labor_law_assistant.calculator.rules import (
    DURATION_RULES,
    NOTICE_RULES,
    PROBATION_DURATION_RULES,
)


def test_every_rule_legal_basis_exists_and_matches_sha256_in_canonical_source() -> None:
    report = validate_rule_provenance()
    assert report.valid
    assert report.checked_rule_count == (
        len(NOTICE_RULES) + len(DURATION_RULES) + len(PROBATION_DURATION_RULES) + 1
    )
    assert report.missing_legal_basis_count == 0
    assert report.issues == ()


def test_external_regulation_rule_retains_article_35_citation() -> None:
    external = next(rule for rule in NOTICE_RULES if "EXTERNAL" in rule.rule_id)
    basis = external.legal_basis[0]
    assert basis.article == 35 and basis.clause == 1 and basis.point == "d"


def test_probation_rules_retain_articles_25_and_26_sha256_digests() -> None:
    for rule in PROBATION_DURATION_RULES:
        assert rule.legal_basis[0].article == 25
        assert rule.legal_basis[0].content_sha256 is not None
        assert len(rule.legal_basis[0].content_sha256) == 64
