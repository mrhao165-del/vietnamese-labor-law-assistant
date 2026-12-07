"""Bounded, non-conclusive Vietnamese clarification planner for missing facts."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    FactCriticality,
    IssueRegistry,
    default_issue_registry,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.missing_facts import (
    MissingFactItem,
    MissingFactReason,
    MissingFactReport,
)

_CRITICALITY_RANK: Mapping[FactCriticality, int] = {
    FactCriticality.CRITICAL: 3,
    FactCriticality.IMPORTANT: 2,
    FactCriticality.OPTIONAL: 1,
}

FORBIDDEN_CONCLUSION_PHRASES_VI: tuple[str, ...] = (
    "được nghỉ",
    "không được nghỉ",
    "bạn phải báo trước",
    "cần báo trước",
    "báo trước 45 ngày",
    "báo trước 30 ngày",
    "báo trước 3 ngày",
    "báo trước 03 ngày",
    "chỉ cần báo trước",
    "có quyền nghỉ ngay",
    "hợp đồng vô hiệu",
    "kết luận cuối cùng",
)

_TEMPLATES_BY_KEY: Mapping[str, str] = {
    "CONTRACT_TYPE": (
        "Bạn vui lòng cho biết hợp đồng lao động hiện tại là loại không xác định thời hạn, "
        "xác định thời hạn từ 12 đến 36 tháng, hay dưới 12 tháng?"
    ),
    "CONTRACT_START_DATE": (
        "Bạn vui lòng cung cấp ngày bắt đầu có hiệu lực chính xác ghi trên hợp đồng "
        "(theo định dạng DD/MM/YYYY)?"
    ),
    "CONTRACT_END_DATE": (
        "Bạn vui lòng cung cấp ngày kết thúc hợp đồng chính xác ghi trên hợp đồng "
        "(theo định dạng DD/MM/YYYY)?"
    ),
    "CONTRACT_SIGNED_DATE": (
        "Bạn vui lòng cho biết ngày ký kết hợp đồng lao động chính xác (theo định dạng DD/MM/YYYY)?"
    ),
    "WAGE_DUE_DATE": (
        "Bạn vui lòng cho biết ngày đến hạn trả lương chính xác theo thỏa thuận/quy chế "
        "(theo định dạng DD/MM/YYYY)?"
    ),
    "NOTICE_GIVEN_DATE": (
        "Bạn vui lòng cho biết ngày chính xác bạn đã gửi thông báo hoặc nộp đơn xin nghỉ việc "
        "(theo định dạng DD/MM/YYYY)?"
    ),
    "TERMINATION_EFFECTIVE_DATE": (
        "Bạn vui lòng cho biết ngày dự kiến chấm dứt hợp đồng hoặc nghỉ việc chính xác "
        "(theo định dạng DD/MM/YYYY)?"
    ),
    "CONTRACT_DURATION": "Thời hạn cụ thể ghi trong hợp đồng lao động là bao nhiêu tháng hoặc năm?",
    "CONTRACT_RENEWAL_COUNT": "Hợp đồng này đã được ký lại hoặc gia hạn mấy lần?",
    "TERMINATION_SPECIAL_CASE": (
        "Bạn có rơi vào trường hợp đặc biệt nào (ví dụ: không được trả đủ lương, bị ngược đãi, "
        "quấy rối tình dục tại nơi làm việc, bố trí sai công việc...) không?"
    ),
    "FORCE_MAJEURE_WAGE_DELAY": (
        "Việc chậm trả lương có xuất phát từ lý do bất khả kháng mà người sử dụng lao động "
        "đã tìm mọi biện pháp khắc phục hay không?"
    ),
    "EMPLOYEE_ROLE": (
        "Công việc hiện tại của bạn là vị trí lao động thông thường hay thuộc ngành, nghề đặc thù "
        "theo quy định riêng của Chính phủ?"
    ),
    "UNPAID_WAGES_DURATION": (
        "Thông tin về thời gian bị nợ hoặc chậm trả lương hiện đang chưa thống nhất; "
        "bạn vui lòng xác nhận chính xác tổng thời gian chậm trả lương là bao lâu?"
    ),
    "UNPAID_WAGES_AMOUNT": (
        "Bạn vui lòng xác nhận số tiền lương đang bị nợ hoặc chậm trả là bao nhiêu?"
    ),
    "TERMINATION_INITIATOR": (
        "Việc chấm dứt hợp đồng hiện do bạn chủ động xin nghỉ, do người sử dụng lao động "
        "quyết định hay hai bên thỏa thuận chấm dứt?"
    ),
    "RESIGNATION_INTENT": (
        "Bạn vui lòng xác nhận rõ bạn có đang có ý định tự xin nghỉ việc hay không?"
    ),
    "HAS_LABOR_CONTRACT": (
        "Bạn và đơn vị sử dụng có giao kết hợp đồng lao động hay quan hệ hợp đồng dân sự/dịch vụ?"
    ),
    "CONTRACT_NATURE": (
        "Bản chất thỏa thuận công việc hiện tại là hợp đồng lao động hay hợp đồng dịch vụ/dân sự?"
    ),
}


class _StrictClarificationModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ClarificationReasonCode(StrEnum):
    """Structured reason explaining why clarification is requested before rule analysis."""

    MISSING_CRITICAL_FACTS = "MISSING_CRITICAL_FACTS"
    CONFLICTING_FACTS = "CONFLICTING_FACTS"
    AMBIGUOUS_TEMPORAL_VALUE = "AMBIGUOUS_TEMPORAL_VALUE"
    INFERRED_FACT_NEEDS_CONFIRMATION = "INFERRED_FACT_NEEDS_CONFIRMATION"
    SPECIAL_EXCEPTION_QUALIFICATION = "SPECIAL_EXCEPTION_QUALIFICATION"


def contains_premature_conclusion(text: str) -> bool:
    """Return True if ``text`` leaks a legal conclusion or notice-day ruling."""
    normalized = " ".join(text.casefold().split())
    return any(phrase in normalized for phrase in FORBIDDEN_CONCLUSION_PHRASES_VI)


class ClarificationQuestion(_StrictClarificationModel):
    """Single deduplicated clarification prompt covering one fact key."""

    fact_key: str = Field(min_length=1)
    issue_codes: tuple[IssueCode, ...] = Field(min_length=1)
    reason_code: ClarificationReasonCode
    priority: int = Field(ge=1)
    question_vi: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_neutral_question(self) -> ClarificationQuestion:
        """Forbid premature legal rulings inside any generated clarification question."""
        if contains_premature_conclusion(self.question_vi):
            raise ValueError("clarification question must not contain a premature legal conclusion")
        return self


class ClarificationPlan(_StrictClarificationModel):
    """Bounded round plan containing neutral questions without legal conclusions."""

    requires_clarification: bool
    reason_code: ClarificationReasonCode | None = None
    fields_needed: tuple[str, ...] = ()
    questions: tuple[ClarificationQuestion, ...] = ()
    formatted_message_vi: str | None = None

    @model_validator(mode="after")
    def validate_plan_consistency(self) -> ClarificationPlan:
        """Keep plan fields consistent and free of premature legal conclusions."""
        if self.formatted_message_vi is not None and contains_premature_conclusion(
            self.formatted_message_vi
        ):
            raise ValueError("formatted_message_vi must not contain a premature legal conclusion")

        if not self.requires_clarification:
            if (
                self.reason_code is not None
                or self.fields_needed
                or self.questions
                or self.formatted_message_vi is not None
            ):
                raise ValueError(
                    "non-clarification plan must have empty questions, fields_needed, and message"
                )
            return self

        if self.reason_code is None:
            raise ValueError("clarification plan requires a non-null reason_code")
        if not self.fields_needed:
            raise ValueError("clarification plan requires at least one entry in fields_needed")
        if self.formatted_message_vi is None or not self.formatted_message_vi.strip():
            raise ValueError("clarification plan requires a non-empty formatted_message_vi")
        return self


def _reason_code_for_items(items: Sequence[MissingFactItem]) -> ClarificationReasonCode:
    reasons = {item.reason for item in items}
    fact_keys = {item.fact_key for item in items}
    if MissingFactReason.CONFLICTING_VALUES in reasons:
        return ClarificationReasonCode.CONFLICTING_FACTS
    if MissingFactReason.NON_EXACT_VALUE in reasons:
        return ClarificationReasonCode.AMBIGUOUS_TEMPORAL_VALUE
    if MissingFactReason.INFERRED_NOT_ALLOWED in reasons:
        return ClarificationReasonCode.INFERRED_FACT_NEEDS_CONFIRMATION
    if MissingFactReason.CONDITIONAL_TRIGGERED in reasons or fact_keys & {
        "TERMINATION_SPECIAL_CASE",
        "FORCE_MAJEURE_WAGE_DELAY",
        "EMPLOYEE_ROLE",
    }:
        return ClarificationReasonCode.SPECIAL_EXCEPTION_QUALIFICATION
    return ClarificationReasonCode.MISSING_CRITICAL_FACTS


def _render_question(
    fact_key: str,
    items: Sequence[MissingFactItem],
    reason_code: ClarificationReasonCode,
    registry: IssueRegistry,
) -> str:
    base = _TEMPLATES_BY_KEY.get(fact_key)
    if base is None:
        for item in items:
            req = registry.get(item.issue_code).requirement_for(fact_key)
            if req is not None:
                base = req.prompt_hint_vi
                break
    if base is None:
        base = f"Bạn vui lòng cung cấp thông tin xác thực cho mục {fact_key}?"

    if reason_code == ClarificationReasonCode.CONFLICTING_FACTS:
        if "chưa thống nhất" in base:
            return base
        return (
            f"Thông tin về {fact_key} hiện có nhiều giá trị khác nhau; bạn vui lòng xác nhận "
            f"lại chính xác: {base}"
        )
    if reason_code == ClarificationReasonCode.AMBIGUOUS_TEMPORAL_VALUE:
        return f"Thông tin thời gian hiện chưa rõ mốc ngày cụ thể. {base}"
    if reason_code == ClarificationReasonCode.INFERRED_FACT_NEEDS_CONFIRMATION:
        return f"Thông tin hiện mới được suy đoán gián tiếp nên cần bạn xác nhận rõ: {base}"
    return base


def build_clarification_plan(
    report: MissingFactReport,
    *,
    registry: IssueRegistry | None = None,
    previously_asked_fact_keys: frozenset[str] = frozenset(),
    max_questions_per_round: int = 3,
    include_important_when_critical_missing: bool = True,
) -> ClarificationPlan:
    """Create a bounded, deduplicated clarification plan ranked by criticality and info value."""
    if max_questions_per_round < 1:
        raise ValueError("max_questions_per_round must be >= 1")

    if not report.requires_clarification or not report.missing_facts:
        return ClarificationPlan(requires_clarification=False)

    active_registry = default_issue_registry() if registry is None else registry

    has_critical = any(
        item.criticality == FactCriticality.CRITICAL for item in report.missing_facts
    )
    candidate_items = [
        item
        for item in report.missing_facts
        if include_important_when_critical_missing
        or not has_critical
        or item.criticality == FactCriticality.CRITICAL
    ]
    if not candidate_items:
        candidate_items = list(report.missing_facts)

    grouped: dict[str, list[MissingFactItem]] = defaultdict(list)
    for item in candidate_items:
        grouped[item.fact_key].append(item)

    askable_groups: list[tuple[str, list[MissingFactItem]]] = []
    for fact_key, items in grouped.items():
        has_conflict = any(item.reason == MissingFactReason.CONFLICTING_VALUES for item in items)
        if fact_key in previously_asked_fact_keys and not has_conflict:
            continue
        askable_groups.append((fact_key, items))

    if not askable_groups:
        remaining_keys = tuple(sorted(grouped.keys()))
        reminder = (
            "Các thông tin cần thiết đã được hỏi ở lượt trước nhưng hiện vẫn chưa có dữ kiện "
            f"xác thực cho: {', '.join(remaining_keys)}. Khi bạn bổ sung đầy đủ các dữ kiện này, "
            "hệ thống mới có thể tiếp tục đối chiếu quy định phù hợp."
        )
        return ClarificationPlan(
            requires_clarification=True,
            reason_code=_reason_code_for_items(candidate_items),
            fields_needed=remaining_keys,
            questions=(),
            formatted_message_vi=reminder,
        )

    def _group_sort_key(entry: tuple[str, list[MissingFactItem]]) -> tuple[int, int, int, str]:
        fact_key, items = entry
        max_crit = max(_CRITICALITY_RANK[item.criticality] for item in items)
        distinct_issues = len({item.issue_code for item in items})
        max_info = max(item.information_value for item in items)
        return (-max_crit, -distinct_issues, -max_info, fact_key)

    ranked_groups = sorted(askable_groups, key=_group_sort_key)[:max_questions_per_round]

    questions: list[ClarificationQuestion] = []
    for index, (fact_key, items) in enumerate(ranked_groups, start=1):
        ordered_issues = tuple(dict.fromkeys(item.issue_code for item in items))
        q_reason = _reason_code_for_items(items)
        question_text = _render_question(fact_key, items, q_reason, active_registry)
        questions.append(
            ClarificationQuestion(
                fact_key=fact_key,
                issue_codes=ordered_issues,
                reason_code=q_reason,
                priority=index,
                question_vi=question_text,
            )
        )

    top_items = [item for _, items in ranked_groups for item in items]
    overall_reason = _reason_code_for_items(top_items)
    fields_needed = tuple(question.fact_key for question in questions)

    lines = [
        "Để đối chiếu đúng quy định pháp luật lao động cho tình huống của bạn, "
        "vui lòng làm rõ các thông tin sau:"
    ]
    for question in questions:
        lines.append(f"{question.priority}. {question.question_vi}")
    lines.append("Hệ thống chưa thể đối chiếu kết quả cụ thể khi các dữ kiện trên chưa đầy đủ.")

    return ClarificationPlan(
        requires_clarification=True,
        reason_code=overall_reason,
        fields_needed=fields_needed,
        questions=tuple(questions),
        formatted_message_vi="\n".join(lines),
    )
