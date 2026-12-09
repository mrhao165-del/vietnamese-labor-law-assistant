"""Offline unit tests for Week-7 Guardrail v2 ClaimKind and TypedClaim schemas."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from vietnamese_labor_law_assistant.guardrails.claim_kinds import (
    ClaimConclusionStrength,
    ClaimKind,
    GuardrailV2ReasonCode,
    TypedClaim,
)


def test_claim_kind_taxonomy_and_typed_claim_guards() -> None:
    assert [kind.value for kind in ClaimKind] == [
        "FACT",
        "LEGAL",
        "CALCULATION",
        "APPLICATION",
        "OPTION",
        "RECOMMENDATION",
    ]
    claim = TypedClaim(
        claim_id="CLM-1",
        kind=ClaimKind.APPLICATION,
        text="Nếu các tình tiết nêu trên chính xác, thời hạn báo trước là 45 ngày.",
        claimed_strength=ClaimConclusionStrength.CONDITIONAL_SUPPORTED,
        parse_inline_references=False,
    )
    assert claim.kind is ClaimKind.APPLICATION
    assert GuardrailV2ReasonCode.APPLICATION_CLAIM_BLOCKED.value == "APPLICATION_CLAIM_BLOCKED"

    with pytest.raises(ValidationError):
        TypedClaim(claim_id="   ", kind=ClaimKind.FACT, text="ok")
    with pytest.raises(ValidationError):
        TypedClaim(claim_id="CLM-2", kind=ClaimKind.FACT, text="   ")
