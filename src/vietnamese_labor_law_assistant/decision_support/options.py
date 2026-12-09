"""Deterministic zero-LLM DecisionOption builder grounded in Week-6 LegalApplications."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from vietnamese_labor_law_assistant.decision_support.application import (
    UNVERIFIED_FACTS_ASSUMPTION_VI,
    CaseRuleEvaluationResult,
    LegalApplication,
)
from vietnamese_labor_law_assistant.decision_support.enums import VerificationStatus
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.models import CaseFact
from vietnamese_labor_law_assistant.decision_support.rules import ConclusionStrength
from vietnamese_labor_law_assistant.guardrails.provenance import (
    CanonicalLawRef,
    DecisionRuleRef,
    ProvenanceRef,
)
from vietnamese_labor_law_assistant.guardrails.verifier_registry import (
    ALLOWED_BOUNDED_ACTION_CATEGORIES,
    DecisionOptionRecord,
)

_NON_SUBSTANTIVE_STRENGTHS: frozenset[ConclusionStrength] = frozenset(
    {
        ConclusionStrength.INSUFFICIENT_FACTS,
        ConclusionStrength.UNSUPPORTED_SCOPE,
    }
)

_RENEWAL_CAVEAT_VI = (
    "Hồ sơ có ghi nhận số lần gia hạn/ký lại hợp đồng: cần đối chiếu thêm Khoản 2 Điều 20 "
    "Bộ luật Lao động 2019 (quy định về giới hạn ký tiếp hợp đồng xác định thời hạn) "
    "ngoài phạm vi quy tắc tự động hiện tại."
)


class _StrictOptionModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _require_non_blank_items(items: tuple[str, ...], field_name: str) -> tuple[str, ...]:
    cleaned: list[str] = []
    for item in items:
        stripped = item.strip()
        if not stripped:
            raise ValueError(f"{field_name} must not contain blank items")
        cleaned.append(stripped)
    return tuple(cleaned)


class DecisionOption(_StrictOptionModel):
    """Structured conditional option linked strictly to verified rule and canonical law refs."""

    option_id: str = Field(pattern=r"^OPT-\d{3}$")
    application_id: str = Field(pattern=r"^APP-\d{3}$")
    issue_code: IssueCode
    condition_vi: str = Field(min_length=1, max_length=600)
    possible_action_vi: str = Field(min_length=1, max_length=600)
    expected_effect_vi: str = Field(min_length=1, max_length=600)
    risks_vi: tuple[str, ...] = Field(min_length=1, max_length=8)
    evidence_refs: tuple[ProvenanceRef, ...] = Field(min_length=1, max_length=12)
    assumptions_vi: tuple[str, ...] = Field(min_length=1, max_length=8)
    next_checks_vi: tuple[str, ...] = Field(min_length=1, max_length=8)
    recommended_action_category: str = Field(min_length=1, max_length=80)

    @field_validator("condition_vi", "possible_action_vi", "expected_effect_vi")
    @classmethod
    def require_non_blank_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("option text field must not be blank")
        return stripped

    @field_validator("risks_vi", "assumptions_vi", "next_checks_vi")
    @classmethod
    def require_non_blank_tuples(cls, value: tuple[str, ...], info: object) -> tuple[str, ...]:
        field_name = getattr(info, "field_name", "field")
        return _require_non_blank_items(value, str(field_name))

    @field_validator("recommended_action_category")
    @classmethod
    def validate_action_category(cls, value: str) -> str:
        if value not in ALLOWED_BOUNDED_ACTION_CATEGORIES:
            raise ValueError(f"recommended_action_category {value!r} is outside bounded allowlist")
        return value

    @model_validator(mode="after")
    def validate_evidence_refs(self) -> DecisionOption:
        """Ensure refs contain only verified rule/law provenance without duplicates."""
        has_rule = False
        has_law = False
        seen_keys: set[tuple[object, ...]] = set()
        for ref in self.evidence_refs:
            if isinstance(ref, DecisionRuleRef):
                has_rule = True
                key: tuple[object, ...] = (
                    ref.ref_type,
                    ref.rule_id,
                    ref.rule_version,
                    ref.application_id,
                )
            elif isinstance(ref, CanonicalLawRef):
                has_law = True
                key = (
                    ref.ref_type,
                    ref.chunk_id,
                    ref.article_number,
                    ref.clause_number,
                    ref.point_label,
                    ref.content_sha256,
                )
            else:
                raise ValueError(
                    "DecisionOption.evidence_refs must contain only DecisionRuleRef and "
                    f"CanonicalLawRef, got {ref.ref_type!r}"
                )
            if key in seen_keys:
                raise ValueError("DecisionOption.evidence_refs must not contain duplicate refs")
            seen_keys.add(key)
        if not has_rule or not has_law:
            raise ValueError(
                "DecisionOption.evidence_refs requires at least one DecisionRuleRef and "
                "one CanonicalLawRef"
            )
        return self


@dataclass(frozen=True)
class _OptionTemplate:
    condition_vi: str
    possible_action_vi: str
    expected_effect_vi: str
    risks_vi: tuple[str, ...]
    next_checks_vi: tuple[str, ...]
    action_category: str


_RULE_OPTION_TEMPLATES: Mapping[str, tuple[_OptionTemplate, ...]] = {
    "DS_ART20_1_A_INDEFINITE": (
        _OptionTemplate(
            condition_vi=(
                "Nếu hợp đồng lao động thực tế là loại không xác định thời hạn và "
                "không có phụ lục chuyển đổi loại hợp đồng."
            ),
            possible_action_vi=(
                "Có thể đối chiếu và lưu giữ bản gốc hợp đồng lao động cùng các phụ lục "
                "liên quan để xác định rõ loại hợp đồng theo điểm a khoản 1 Điều 20."
            ),
            expected_effect_vi=(
                "Hợp đồng không ấn định thời điểm chấm dứt hiệu lực; khi phát sinh nhu cầu "
                "chấm dứt về sau sẽ áp dụng khung quy định tương ứng với hợp đồng không xác định "
                "thời hạn nếu đủ điều kiện luật định."
            ),
            risks_vi=(
                "Tên gọi ghi trên hợp đồng có thể khác bản chất thực tế hoặc có phụ lục sửa đổi "
                "chưa được cung cấp.",
            ),
            next_checks_vi=(
                "Bạn nên kiểm tra lại bản gốc hợp đồng, ngày hiệu lực, chữ ký hai bên và toàn bộ "
                "phụ lục điều chỉnh (nếu có).",
            ),
            action_category="VERIFY_CONTRACT",
        ),
    ),
    "DS_ART20_1_B_FIXED_WITHIN_LIMIT": (
        _OptionTemplate(
            condition_vi=(
                "Nếu mốc ngày bắt đầu và kết thúc đã nêu phản ánh đúng hợp đồng xác định "
                "thời hạn hiện hành."
            ),
            possible_action_vi=(
                "Có thể ghi nhận thời hạn hợp đồng đang nằm dưới trần tối đa 36 tháng theo "
                "điểm b khoản 1 Điều 20 và tiếp tục theo dõi mốc hết hạn."
            ),
            expected_effect_vi=(
                "Khoảng thời gian ghi nhận phù hợp giới hạn tối đa 36 tháng của hợp đồng xác định "
                "thời hạn theo điểm b khoản 1 Điều 20."
            ),
            risks_vi=(
                "Nếu đã từng ký tiếp nhiều lần hoặc có giai đoạn làm việc sau khi hết hạn, "
                "cần xem xét thêm Khoản 2 Điều 20 (ngoài phạm vi phép tính đơn kỳ).",
            ),
            next_checks_vi=(
                "Bạn nên đối chiếu ngày bắt đầu, ngày kết thúc trên bản gốc hợp đồng và rà soát "
                "lịch sử các hợp đồng đã ký trước đó với cùng người sử dụng lao động.",
            ),
            action_category="VERIFY_TIMELINE",
        ),
    ),
    "DS_ART20_1_B_FIXED_AT_LIMIT": (
        _OptionTemplate(
            condition_vi=(
                "Nếu mốc ngày nêu ra đúng với bản gốc và thời hạn hợp đồng chạm đúng mốc "
                "36 tháng theo điểm b khoản 1 Điều 20."
            ),
            possible_action_vi=(
                "Có thể rà soát kỹ cách tính ngày bao gồm/không bao gồm ngày cuối cùng trên "
                "văn bản hợp đồng và lịch sử phụ lục gia hạn."
            ),
            expected_effect_vi=(
                "Hợp đồng ở đúng ranh giới tối đa 36 tháng; mọi điều chỉnh kéo dài thêm thời hạn "
                "cần cân nhắc quy định về giới hạn hợp đồng xác định thời hạn."
            ),
            risks_vi=(
                "Sai lệch 01 ngày do quy ước tính ngày hiệu lực hoặc phụ lục gia hạn có thể làm "
                "thời hạn vượt trần 36 tháng.",
            ),
            next_checks_vi=(
                "Bạn nên kiểm tra chính xác điều khoản hiệu lực và thời điểm chấm dứt trên hợp "
                "đồng, cân nhắc tham vấn luật sư nếu có phụ lục kéo dài thời hạn.",
            ),
            action_category="VERIFY_TIMELINE",
        ),
    ),
    "DS_ART20_1_B_FIXED_EXCEEDS_LIMIT": (
        _OptionTemplate(
            condition_vi=(
                "Nếu mốc ngày thực tế trên hợp đồng xác định thời hạn vượt quá trần 36 tháng "
                "theo điểm b khoản 1 Điều 20."
            ),
            possible_action_vi=(
                "Có thể đối chiếu lại xem đây là lỗi ghi ngày trên hợp đồng hay tổng hợp nhiều "
                "hợp đồng liên tiếp, sau đó trao đổi bằng văn bản để làm rõ loại hợp đồng."
            ),
            expected_effect_vi=(
                "Giúp xác định rõ cơ sở thực tế trước khi đánh giá hệ quả pháp lý đối với "
                "điều khoản thời hạn vượt quá 36 tháng."
            ),
            risks_vi=(
                "Hệ quả chuyển loại hoặc xử lý điều khoản vượt trần phụ thuộc hồ sơ ký kết thực tế "
                "và không thể kết luận một chiều chỉ từ dữ kiện chưa xác minh.",
            ),
            next_checks_vi=(
                "Bạn nên tập hợp bản gốc hợp đồng, các phụ lục sửa đổi và bảng theo dõi thời gian "
                "làm việc thực tế.",
            ),
            action_category="VERIFY_CONTRACT",
        ),
        _OptionTemplate(
            condition_vi=(
                "Nếu hai bên có tranh chấp hoặc cách hiểu khác nhau về thời hạn vượt quá 36 tháng."
            ),
            possible_action_vi=(
                "Có thể cân nhắc tham vấn luật sư lao động hoặc liên hệ cơ quan quản lý lao động "
                "địa phương để được hướng dẫn cụ thể theo hồ sơ gốc."
            ),
            expected_effect_vi=(
                "Giảm rủi ro hiểu sai loại hợp đồng và thời hạn báo trước khi phát sinh chấm dứt "
                "hợp đồng lao động."
            ),
            risks_vi=(
                "Tự áp dụng thời hạn báo trước sai loại hợp đồng có thể dẫn tới rủi ro chấm dứt "
                "trái quy định.",
            ),
            next_checks_vi=(
                "Bạn nên chuẩn bị tóm tắt diễn biến ký hợp đồng kèm tài liệu chứng minh trước khi "
                "tham vấn chuyên môn.",
            ),
            action_category="CONSULT_COUNSEL",
        ),
    ),
    "DS_ART35_1_A_INDEFINITE_NOTICE_45D": (
        _OptionTemplate(
            condition_vi=(
                "Nếu hợp đồng là không xác định thời hạn, không thuộc ngành nghề đặc thù và "
                "không thuộc ngoại lệ tại khoản 2 Điều 35."
            ),
            possible_action_vi=(
                "Có thể cân nhắc chuẩn bị thông báo đơn phương chấm dứt hợp đồng bằng văn bản và "
                "bảo đảm thời hạn báo trước ít nhất 45 ngày theo điểm a khoản 1 Điều 35."
            ),
            expected_effect_vi=(
                "Đáp ứng điều kiện thời hạn báo trước thông thường đối với hợp đồng không xác định "
                "thời hạn khi người lao động đơn phương chấm dứt."
            ),
            risks_vi=(
                "Nghỉ việc trước khi đủ 45 ngày báo trước (khi không thuộc khoản 2 Điều 35) có thể "
                "làm phát sinh rủi ro vi phạm nghĩa vụ báo trước.",
                "Nếu thiếu bằng chứng về ngày người sử dụng lao động nhận thông báo, có thể phát "
                "sinh tranh chấp về mốc tính thời hạn.",
            ),
            next_checks_vi=(
                "Bạn nên đối chiếu loại hợp đồng trên bản gốc, xác nhận rõ mốc ngày gửi/nhận "
                "thông báo và lưu giữ xác nhận bàn giao (email, biên nhận).",
            ),
            action_category="PREPARE_NOTICE",
        ),
    ),
    "DS_ART35_1_B_FIXED_12_36_NOTICE_30D": (
        _OptionTemplate(
            condition_vi=(
                "Nếu hợp đồng xác định thời hạn từ 12 tháng đến 36 tháng, không thuộc ngành nghề "
                "đặc thù và không thuộc khoản 2 Điều 35."
            ),
            possible_action_vi=(
                "Có thể cân nhắc gửi thông báo đơn phương chấm dứt bằng văn bản và bảo đảm báo "
                "trước ít nhất 30 ngày theo điểm b khoản 1 Điều 35."
            ),
            expected_effect_vi=(
                "Đáp ứng điều kiện thời hạn báo trước thông thường cho hợp đồng xác định thời hạn "
                "từ 12 tháng đến 36 tháng."
            ),
            risks_vi=(
                "Nếu hợp đồng thực tế đã chuyển thành không xác định thời hạn hoặc có phụ lục thay "
                "đổi thời hạn, mốc 30 ngày có thể không còn phù hợp.",
            ),
            next_checks_vi=(
                "Bạn nên kiểm tra lại thời hạn ghi trên hợp đồng, lịch sử ký lại hợp đồng và lưu "
                "bằng chứng ngày gửi thông báo nghỉ việc.",
            ),
            action_category="PREPARE_NOTICE",
        ),
    ),
    "DS_ART35_1_C_FIXED_UNDER_12_NOTICE_3WD": (
        _OptionTemplate(
            condition_vi=(
                "Nếu hợp đồng xác định thời hạn dưới 12 tháng, không thuộc ngành nghề đặc thù và "
                "không thuộc khoản 2 Điều 35."
            ),
            possible_action_vi=(
                "Có thể cân nhắc gửi thông báo đơn phương chấm dứt bằng văn bản và bảo đảm báo "
                "trước ít nhất 03 ngày làm việc theo điểm c khoản 1 Điều 35 (không được tự quy đổi "
                "sang ngày lịch)."
            ),
            expected_effect_vi=(
                "Đáp ứng điều kiện báo trước tối thiểu 03 ngày làm việc theo điểm c khoản 1 Điều "
                "35 nếu lịch làm việc thực tế được xác định chính xác."
            ),
            risks_vi=(
                "Tự quy đổi 03 ngày làm việc sang ngày thông thường (bỏ qua ngày nghỉ hằng tuần "
                "hoặc ngày lễ) có thể dẫn tới thiếu thời hạn báo trước.",
            ),
            next_checks_vi=(
                "Bạn nên đối chiếu lịch làm việc hằng tuần, ngày nghỉ lễ theo nội quy lao động và "
                "lưu bằng chứng thời điểm gửi thông báo.",
            ),
            action_category="PREPARE_NOTICE",
        ),
    ),
    "DS_ART35_1_D_SPECIAL_OCCUPATION_EXTERNAL": (
        _OptionTemplate(
            condition_vi=(
                "Nếu vị trí/công việc thực tế thuộc nhóm ngành, nghề hoặc công việc đặc thù theo "
                "điểm d khoản 1 Điều 35."
            ),
            possible_action_vi=(
                "Cần tra cứu văn bản quy định chi tiết của Chính phủ áp dụng cho ngành nghề đặc "
                "thù (nằm ngoài phạm vi snapshot hiện tại) trước khi chốt mốc báo trước."
            ),
            expected_effect_vi=(
                "Tránh áp dụng nhầm thời hạn báo trước thông thường khi pháp luật yêu cầu thời "
                "hạn riêng theo quy định của Chính phủ."
            ),
            risks_vi=(
                "Snapshot hiện tại không chứa nghị định hướng dẫn chi tiết nên hệ thống không "
                "ấn định thời lượng báo trước cụ thể.",
            ),
            next_checks_vi=(
                "Bạn nên kiểm tra chức danh/mô tả công việc trên hợp đồng và cân nhắc tham vấn "
                "luật sư hoặc cơ quan quản lý lao động để tra cứu đúng nghị định đang hiệu lực.",
            ),
            action_category="CONSULT_COUNSEL",
        ),
    ),
    "DS_ART35_2_A_WORK_OR_LOCATION_NOT_AS_AGREED": (
        _OptionTemplate(
            condition_vi=(
                "Nếu thực tế không được bố trí đúng công việc, địa điểm hoặc điều kiện làm việc "
                "theo thỏa thuận và không thuộc trường hợp điều chuyển tạm thời theo Điều 29."
            ),
            possible_action_vi=(
                "Có thể cân nhắc rà soát chứng cứ so sánh giữa thỏa thuận trong hợp đồng và phân "
                "công thực tế trước khi thực hiện quyền nghỉ không báo trước theo điểm a khoản 2 "
                "Điều 35."
            ),
            expected_effect_vi=(
                "Làm rõ cơ sở áp dụng ngoại lệ không phải báo trước theo điểm a khoản 2 Điều 35 "
                "nếu các tình tiết được chứng minh bằng tài liệu."
            ),
            risks_vi=(
                "Nếu việc điều chuyển thuộc trường hợp hợp pháp theo Điều 29 hoặc thiếu chứng cứ "
                "về sai khác công việc/địa điểm, việc nghỉ ngay có thể bị tranh chấp.",
            ),
            next_checks_vi=(
                "Bạn nên thu thập hợp đồng, phụ lục mô tả công việc, quyết định/email điều chuyển "
                "và trao đổi phản hồi với người sử dụng lao động.",
            ),
            action_category="GATHER_EVIDENCE",
        ),
    ),
    "DS_ART35_2_B_UNPAID_WAGES_NO_FORCE_MAJEURE": (
        _OptionTemplate(
            condition_vi=(
                "Nếu người sử dụng lao động không trả đủ hoặc trả lương không đúng hạn và không "
                "thuộc ngoại lệ bất khả kháng tại khoản 4 Điều 97."
            ),
            possible_action_vi=(
                "Có thể cân nhắc đối chiếu chứng từ lương, gửi văn bản ghi nhận tình trạng chậm/nợ "
                "lương trước khi xem xét áp dụng điểm b khoản 2 Điều 35."
            ),
            expected_effect_vi=(
                "Tạo hồ sơ chứng cứ rõ ràng về việc chậm trả lương không thuộc trường hợp bất khả "
                "kháng nếu phát sinh đối chiếu hoặc giải quyết tranh chấp."
            ),
            risks_vi=(
                "Nếu người sử dụng lao động chứng minh được có lý do bất khả kháng thuộc khoản 4 "
                "Điều 97 hoặc lịch trả lương khác với lời trình bày, quyền nghỉ ngay có thể bị "
                "tranh chấp.",
            ),
            next_checks_vi=(
                "Bạn nên lưu giữ bảng lương, sao kê ngân hàng, điều khoản kỳ hạn trả lương trong "
                "hợp đồng và các email/thông báo đòi lương.",
            ),
            action_category="GATHER_EVIDENCE",
        ),
    ),
    "DS_ART35_2_B_UNPAID_WAGES_FORCE_MAJEURE_EXCEPTION": (
        _OptionTemplate(
            condition_vi=(
                "Nếu việc chậm trả lương có yếu tố lý do bất khả kháng theo khoản 4 Điều 97 "
                "(người lao động không mặc nhiên được nghỉ không báo trước theo điểm b "
                "khoản 2 Điều 35)."
            ),
            possible_action_vi=(
                "Có thể cân nhắc kiểm tra số ngày chậm trả thực tế so với mốc 30 ngày, điều kiện "
                "người sử dụng lao động đã tìm mọi biện pháp khắc phục, và mốc 15 ngày đối với "
                "khoản đền bù lãi theo khoản 4 Điều 97."
            ),
            expected_effect_vi=(
                "Xác định rõ việc chậm trả có vượt phạm vi ngoại lệ bất khả kháng của khoản 4 "
                "Điều 97 hay không trước khi quyết định thời điểm chấm dứt hợp đồng."
            ),
            risks_vi=(
                "Tự ý nghỉ ngay khi chưa làm rõ điều kiện bất khả kháng và mốc 30 ngày tại "
                "khoản 4 Điều 97 có thể làm phát sinh rủi ro bị coi là thiếu báo trước.",
            ),
            next_checks_vi=(
                "Bạn nên thu thập thông báo về lý do bất khả kháng, ngày đến hạn trả lương, sao kê "
                "lương và văn bản ghi nhận biện pháp khắc phục của doanh nghiệp.",
            ),
            action_category="GATHER_EVIDENCE",
        ),
        _OptionTemplate(
            condition_vi=(
                "Nếu muốn giảm thiểu rủi ro tranh chấp trong trường hợp yếu tố bất khả kháng "
                "chưa rõ ràng."
            ),
            possible_action_vi=(
                "Có thể cân nhắc trao đổi bằng văn bản với người sử dụng lao động về lộ trình trả "
                "lương hoặc tham vấn luật sư/cơ quan lao động trước khi nghỉ việc."
            ),
            expected_effect_vi=(
                "Hạn chế rủi ro đơn phương chấm dứt khi căn cứ ngoại lệ còn tranh cãi và bảo lưu "
                "bằng chứng trao đổi thiện chí."
            ),
            risks_vi=(
                "Quá trình xác minh lý do bất khả kháng có thể kéo dài nếu hai bên thiếu thỏa "
                "thuận bằng văn bản.",
            ),
            next_checks_vi=(
                "Bạn nên lưu toàn bộ biên bản/email trao đổi về kỳ hạn trả lương và cân nhắc liên "
                "hệ chuyên gia pháp lý lao động.",
            ),
            action_category="DOCUMENT_COMMUNICATION",
        ),
    ),
    "DS_ART35_2_C_MISTREATMENT_OR_FORCED_LABOR": (
        _OptionTemplate(
            condition_vi=(
                "Nếu thực tế có hành vi ngược đãi, đánh đập, nhục mạ hoặc cưỡng bức lao động "
                "theo điểm c khoản 2 Điều 35."
            ),
            possible_action_vi=(
                "Có thể cân nhắc lưu giữ chứng cứ liên quan và xem xét thông báo bằng văn bản khi "
                "áp dụng điểm c khoản 2 Điều 35, đồng thời cân nhắc liên hệ cơ quan có thẩm quyền "
                "nếu cần bảo vệ an toàn."
            ),
            expected_effect_vi=(
                "Hỗ trợ bảo vệ quyền lợi và chứng minh căn cứ nghỉ không cần báo trước theo "
                "điểm c khoản 2 Điều 35 nếu xảy ra tranh chấp."
            ),
            risks_vi=(
                "Nếu thiếu tài liệu/nhân chứng khách quan chứng minh hành vi vi phạm, có thể gặp "
                "khó khăn khi giải quyết tranh chấp lao động.",
            ),
            next_checks_vi=(
                "Bạn nên thu thập tin nhắn, văn bản, hồ sơ y tế (nếu có), thông tin người làm "
                "chứng và cân nhắc liên hệ cơ quan lao động hoặc luật sư.",
            ),
            action_category="CONTACT_LABOR_AUTHORITY",
        ),
    ),
    "DS_ART35_2_D_WORKPLACE_SEXUAL_HARASSMENT": (
        _OptionTemplate(
            condition_vi=(
                "Nếu thực tế xảy ra hành vi quấy rối tình dục tại nơi làm việc theo điểm d "
                "khoản 2 Điều 35."
            ),
            possible_action_vi=(
                "Có thể cân nhắc lưu giữ chứng cứ, rà soát quy trình khiếu nại nội bộ và cân nhắc "
                "tham vấn luật sư hoặc cơ quan có thẩm quyền song song với xem xét điểm d khoản 2 "
                "Điều 35."
            ),
            expected_effect_vi=(
                "Bảo toàn bằng chứng cho việc thực hiện quyền đơn phương chấm dứt không cần báo "
                "trước theo điểm d khoản 2 Điều 35 và các thủ tục bảo vệ liên quan."
            ),
            risks_vi=(
                "Việc chứng minh hành vi tại nơi làm việc đòi hỏi chứng cứ hợp pháp và thận trọng "
                "về quyền riêng tư/bảo mật.",
            ),
            next_checks_vi=(
                "Bạn nên bảo lưu tin nhắn, email, nhật ký sự việc, nhân chứng và cân nhắc tham vấn "
                "luật sư hoặc cơ quan lao động địa phương.",
            ),
            action_category="CONTACT_LABOR_AUTHORITY",
        ),
    ),
    "DS_ART35_2_DD_PREGNANT_MEDICAL": (
        _OptionTemplate(
            condition_vi=(
                "Nếu lao động nữ mang thai có xác nhận của cơ sở khám bệnh, chữa bệnh có thẩm "
                "quyền về việc tiếp tục làm việc ảnh hưởng xấu tới thai nhi theo khoản 1 Điều 138."
            ),
            possible_action_vi=(
                "Có thể cân nhắc chuẩn bị giấy xác nhận y tế hợp lệ và gửi thông báo kèm hồ sơ "
                "theo điểm đ khoản 2 Điều 35 và khoản 1 Điều 138."
            ),
            expected_effect_vi=(
                "Là cơ sở đối chiếu để thực hiện quyền đơn phương chấm dứt không cần báo trước "
                "theo điểm đ khoản 2 Điều 35."
            ),
            risks_vi=(
                "Thiếu xác nhận từ cơ sở khám bệnh, chữa bệnh có thẩm quyền theo Điều 138 có thể "
                "làm hồ sơ không đủ điều kiện áp dụng ngoại lệ này.",
            ),
            next_checks_vi=(
                "Bạn nên kiểm tra tính hợp lệ của giấy xác nhận y tế theo khoản 1 Điều 138 và lưu "
                "bản sao cùng biên nhận nộp thông báo cho người sử dụng lao động.",
            ),
            action_category="GATHER_EVIDENCE",
        ),
    ),
    "DS_ART35_2_E_RETIREMENT_AGE": (
        _OptionTemplate(
            condition_vi=(
                "Nếu người lao động đủ tuổi nghỉ hưu theo Điều 169 và hai bên không có thỏa thuận "
                "khác."
            ),
            possible_action_vi=(
                "Có thể cân nhắc đối chiếu lộ trình tuổi nghỉ hưu tại Điều 169 và rà soát thỏa "
                "thuận trong hợp đồng trước khi áp dụng điểm e khoản 2 Điều 35."
            ),
            expected_effect_vi=(
                "Làm rõ điều kiện hưởng ngoại lệ không cần báo trước theo điểm e khoản 2 Điều 35."
            ),
            risks_vi=(
                "Nếu chưa đến đúng mốc tuổi nghỉ hưu theo lộ trình Điều 169 hoặc có thỏa thuận "
                "riêng giữa hai bên, ngoại lệ này có thể không áp dụng.",
            ),
            next_checks_vi=(
                "Bạn nên kiểm tra giấy tờ nhân thân, sổ bảo hiểm xã hội, điều khoản thỏa thuận "
                "trong hợp đồng và lộ trình tuổi nghỉ hưu tại Điều 169.",
            ),
            action_category="VERIFY_TIMELINE",
        ),
    ),
    "DS_ART35_2_G_DISHONEST_INFORMATION": (
        _OptionTemplate(
            condition_vi=(
                "Nếu người sử dụng lao động cung cấp thông tin không trung thực theo khoản 1 "
                "Điều 16 làm ảnh hưởng đến việc thực hiện hợp đồng."
            ),
            possible_action_vi=(
                "Có thể cân nhắc tổng hợp bằng chứng về thông tin đã cung cấp khi giao kết và "
                "mức độ ảnh hưởng thực tế trước khi xem xét điểm g khoản 2 Điều 35."
            ),
            expected_effect_vi=(
                "Tạo cơ sở đối chiếu rõ ràng cho việc áp dụng quyền nghỉ không báo trước theo "
                "điểm g khoản 2 Điều 35."
            ),
            risks_vi=(
                "Nếu thông tin sai lệch không thuộc phạm vi khoản 1 Điều 16 hoặc không chứng minh "
                "được tác động đến việc thực hiện hợp đồng, có thể phát sinh tranh chấp.",
            ),
            next_checks_vi=(
                "Bạn nên lưu giữ thư mời nhận việc, tin tuyển dụng, email trao đổi khi giao kết, "
                "hợp đồng lao động và tài liệu thể hiện sai lệch thực tế.",
            ),
            action_category="GATHER_EVIDENCE",
        ),
    ),
}

SUPPORTED_OPTION_RULE_IDS: frozenset[str] = frozenset(_RULE_OPTION_TEMPLATES.keys())


def _build_evidence_refs(app: LegalApplication) -> tuple[ProvenanceRef, ...]:
    assert app.rule_id is not None and app.rule_version is not None
    refs: list[ProvenanceRef] = [
        DecisionRuleRef(
            rule_id=app.rule_id,
            rule_version=app.rule_version,
            application_id=app.application_id,
        )
    ]
    seen_law: set[tuple[str, int, int | None, str | None, str]] = set()
    for basis in app.legal_basis:
        key = (
            basis.source_chunk_id,
            basis.article,
            basis.clause,
            basis.point,
            basis.content_sha256,
        )
        if key in seen_law:
            continue
        seen_law.add(key)
        refs.append(
            CanonicalLawRef(
                chunk_id=basis.source_chunk_id,
                article_number=basis.article,
                clause_number=basis.clause,
                point_label=basis.point,
                content_sha256=basis.content_sha256,
            )
        )
    return tuple(refs)


def _merge_assumptions(
    app: LegalApplication,
    facts_by_id: Mapping[str, CaseFact],
) -> tuple[str, ...]:
    items: list[str] = [a.strip() for a in app.assumptions if a.strip()]
    used_facts = [facts_by_id[fid] for fid in app.facts_used if fid in facts_by_id]
    has_unverified = (
        any(f.verification_status is VerificationStatus.UNVERIFIED for f in used_facts)
        or not used_facts
    )
    if has_unverified and UNVERIFIED_FACTS_ASSUMPTION_VI not in items:
        items.insert(0, UNVERIFIED_FACTS_ASSUMPTION_VI)
    return tuple(dict.fromkeys(items))[:8]


def _merge_risks(
    template_risks: tuple[str, ...],
    app: LegalApplication,
    has_renewal_fact: bool,
) -> tuple[str, ...]:
    items = list(template_risks)
    if app.issue_code is IssueCode.CONTRACT_TERM and has_renewal_fact:
        items.append(_RENEWAL_CAVEAT_VI)
    for caveat in app.caveats:
        stripped = caveat.strip()
        if stripped and stripped not in items and len(items) < 8:
            items.append(stripped)
    return tuple(dict.fromkeys(items))[:8]


def build_decision_options(
    rule_evaluation: CaseRuleEvaluationResult,
    *,
    facts: Sequence[CaseFact] = (),
) -> tuple[DecisionOption, ...]:
    """Generate deterministic conditional DecisionOptions for matched REVIEWED_ACTIVE rules."""
    facts_by_id = {f.fact_id: f for f in facts}
    has_renewal_fact = any(f.fact_key == "CONTRACT_RENEWAL_COUNT" for f in facts)
    options: list[DecisionOption] = []
    next_index = 1

    for app in rule_evaluation.applications:
        if (
            app.rule_id is None
            or app.rule_version is None
            or app.conclusion_strength in _NON_SUBSTANTIVE_STRENGTHS
            or not app.legal_basis
        ):
            continue
        templates = _RULE_OPTION_TEMPLATES.get(app.rule_id)
        if not templates:
            continue
        evidence_refs = _build_evidence_refs(app)
        assumptions = _merge_assumptions(app, facts_by_id)
        for tmpl in templates:
            options.append(
                DecisionOption(
                    option_id=f"OPT-{next_index:03d}",
                    application_id=app.application_id,
                    issue_code=app.issue_code,
                    condition_vi=tmpl.condition_vi,
                    possible_action_vi=tmpl.possible_action_vi,
                    expected_effect_vi=tmpl.expected_effect_vi,
                    risks_vi=_merge_risks(tmpl.risks_vi, app, has_renewal_fact),
                    evidence_refs=evidence_refs,
                    assumptions_vi=assumptions,
                    next_checks_vi=tmpl.next_checks_vi,
                    recommended_action_category=tmpl.action_category,
                )
            )
            next_index += 1

    return tuple(options)


def to_decision_option_records(
    options: Sequence[DecisionOption],
) -> tuple[DecisionOptionRecord, ...]:
    """Project domain DecisionOptions into acyclic Guardrail v2 snapshot records."""
    records: list[DecisionOptionRecord] = []
    for opt in options:
        rule_ids = tuple(
            dict.fromkeys(
                ref.rule_id for ref in opt.evidence_refs if isinstance(ref, DecisionRuleRef)
            )
        )
        chunk_ids = tuple(
            dict.fromkeys(
                ref.chunk_id for ref in opt.evidence_refs if isinstance(ref, CanonicalLawRef)
            )
        )
        records.append(
            DecisionOptionRecord(
                option_id=opt.option_id,
                condition_vi=opt.condition_vi,
                risks_vi=opt.risks_vi,
                assumptions_vi=opt.assumptions_vi,
                next_checks_vi=opt.next_checks_vi,
                linked_rule_ids=rule_ids,
                linked_chunk_ids=chunk_ids,
            )
        )
    return tuple(records)
