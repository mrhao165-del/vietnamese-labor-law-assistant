from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from vietnamese_labor_law_assistant.calculator.enums import (
    ContractDurationType,
    ContractType,
    ProbationJobLevel,
)
from vietnamese_labor_law_assistant.calculator.errors import RuleVersionUnavailableError
from vietnamese_labor_law_assistant.calculator.models import NoticePeriodInput, ProbationTermsInput
from vietnamese_labor_law_assistant.calculator.rule_resolver import (
    CalculatorProvisionSnapshot,
    CalculatorRuleResolver,
)
from vietnamese_labor_law_assistant.calculator.rules import (
    NOTICE_RULES,
    SOURCE_CHUNK_ARTICLE_20,
    SOURCE_CHUNK_ARTICLE_25_2,
    SOURCE_CHUNK_ARTICLE_26,
    SOURCE_CHUNK_ARTICLE_35_NOTICE,
)
from vietnamese_labor_law_assistant.calculator.service import CalculatorService

_SHA_20 = "f48ab9ffee77e7c439dfd0ba82c2a9c6447a65aedbfc9c547168e9befe726647"
_SHA_25_2 = "dfc1307a7176d9dcc234b685494a80c1630f3c7a1d203f0ae25f4d6dc6bed15c"
_SHA_26 = "79e7d41e013763cc49584ae983d5b221b6a3ff76ea754704359bb9c4e8d908fa"
_SHA_35_1 = "4eca02e1d518da815fc03a42b0bce261ca96a36d384651a00782074f6d4a6e71"


def _snap(
    *,
    pv_id: str,
    article: int,
    clause: int | None,
    chunk_id: str,
    sha256: str,
    point_labels: tuple[str, ...] = (),
    valid_from: date = date(2021, 1, 1),
    valid_to: date | None = date(2027, 1, 1),
    status: str = "EFFECTIVE",
) -> CalculatorProvisionSnapshot:
    return CalculatorProvisionSnapshot.model_validate(
        {
            "provision_version_id": pv_id,
            "document_id": "labor_law",
            "document_version_id": "labor_law@snapshot-2026-07-10",
            "article_number": article,
            "clause_number": clause,
            "point_labels": point_labels,
            "source_chunk_id": chunk_id,
            "content_sha256": sha256,
            "valid_from": valid_from,
            "valid_to": valid_to,
            "status": status,
        }
    )


def test_calculator_rule_resolver_syncs_and_fails_closed() -> None:
    svc = CalculatorService()
    notice_snap = _snap(
        pv_id="llpv_35_1",
        article=35,
        clause=1,
        chunk_id=SOURCE_CHUNK_ARTICLE_35_NOTICE,
        sha256=_SHA_35_1,
        point_labels=("a",),
    )
    dur_snap = _snap(
        pv_id="llpv_20_1",
        article=20,
        clause=1,
        chunk_id=SOURCE_CHUNK_ARTICLE_20,
        sha256=_SHA_20,
        point_labels=("b",),
    )
    prob_dur_snap = _snap(
        pv_id="llpv_25_2",
        article=25,
        clause=2,
        chunk_id=SOURCE_CHUNK_ARTICLE_25_2,
        sha256=_SHA_25_2,
    )
    prob_wage_snap = _snap(
        pv_id="llpv_26",
        article=26,
        clause=None,
        chunk_id=SOURCE_CHUNK_ARTICLE_26,
        sha256=_SHA_26,
    )

    n_rule = svc.resolve_notice_rule(
        NoticePeriodInput(contract_type=ContractType.INDEFINITE),
        as_of_date=date(2023, 6, 1),
        active_provisions=(notice_snap,),
    )
    assert n_rule.rule_id == "NOTICE_ART35_1_A_INDEFINITE"

    d_rule = svc.resolve_contract_duration_rule(
        ContractDurationType.FIXED_TERM,
        as_of_date=date(2023, 6, 1),
        active_provisions=(dur_snap,),
    )
    assert d_rule.rule_id == "CONTRACT_ART20_1_B_FIXED_MAX_36_MONTHS"

    p_dur, p_wage = svc.resolve_probation_rules(
        ProbationTermsInput(
            job_level=ProbationJobLevel.COLLEGE_OR_HIGHER, probation_wage_percent=90.0
        ),
        as_of_date=date(2023, 6, 1),
        active_provisions=(prob_dur_snap, prob_wage_snap),
    )
    assert p_dur.rule_id == "PROBATION_ART25_2_COLLEGE_OR_HIGHER"
    assert p_wage is not None and p_wage.rule_id == "PROBATION_ART26_MIN_85_PERCENT"

    # Amended statute SHA-256 drift must fail closed with RULE_VERSION_UNAVAILABLE
    with pytest.raises(RuleVersionUnavailableError) as sha_err:
        svc.resolve_notice_rule(
            NoticePeriodInput(contract_type=ContractType.INDEFINITE),
            as_of_date=date(2023, 6, 1),
            active_provisions=(notice_snap.model_copy(update={"content_sha256": "0" * 64}),),
        )
    assert "CONTENT_SHA256_MISMATCH" in sha_err.value.failure_codes

    # Provision expired before query date fails closed
    with pytest.raises(RuleVersionUnavailableError) as win_err:
        svc.resolve_notice_rule(
            NoticePeriodInput(contract_type=ContractType.INDEFINITE),
            as_of_date=date(2027, 6, 1),
            active_provisions=(notice_snap,),
        )
    assert "PROVISION_NOT_EFFECTIVE_AT_DATE" in win_err.value.failure_codes

    # DRAFT provision fails closed
    with pytest.raises(RuleVersionUnavailableError) as draft_err:
        svc.resolve_probation_rules(
            ProbationTermsInput(job_level=ProbationJobLevel.COLLEGE_OR_HIGHER),
            as_of_date=date(2023, 6, 1),
            active_provisions=(prob_dur_snap.model_copy(update={"status": "DRAFT"}),),
        )
    assert "PROVISION_DRAFT_STATUS" in draft_err.value.failure_codes

    # Custom overlapping rule versions fail closed ambiguously
    dup_rule = replace(NOTICE_RULES[0], rule_version="1.1.0")
    ambig_resolver = CalculatorRuleResolver(notice_rules=(NOTICE_RULES[0], dup_rule))
    with pytest.raises(RuleVersionUnavailableError) as amb_err:
        ambig_resolver.resolve_notice_rule(
            NoticePeriodInput(contract_type=ContractType.INDEFINITE),
            as_of_date=date(2023, 6, 1),
            active_provisions=(notice_snap,),
        )
    assert "AMBIGUOUS_RULE_VERSION" in amb_err.value.failure_codes
