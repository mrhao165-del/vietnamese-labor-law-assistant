# Đặc tả Kỹ thuật Giai đoạn B (`v1.2` — Tuần 5–8): Evidence Plan, Decision Rules, Guardrail v2 & Options/What-if

> **Trạng thái:** `RELEASE_READY_FROZEN` — Tuần 5 (`EvidencePlan`, `CaseAnalysisPolicy`, `execute_batch`, `CaseEvidenceExecutor`), Tuần 6 (`DecisionRule`, `provenance`, `application`, `service` với 16 `REVIEWED_ACTIVE` rules, 0 LLM calls), Tuần 7 (`guardrails/{claim_kinds,provenance,verifier_registry,decision_support}.py`, `decision_support/narrative.py`, `agent/case_guardrail_runner.py`, ADR `adr_guardrail_v2_provenance.md`), và Tuần 8 (`options.py`, domain-only `what_if.py` không mở HTTP endpoint, nối runtime `api/dependencies.py`, `CaseAnalysisSections` 6 mục, `intake.py` `GeneratedCaseIntakeResult`, [v1_2_release_notes.md](../releases/v1_2_release_notes.md)) hoàn tất: **18/18** offline gates & **3/3** live CPU LLM gates `PASS` trên `gemini-3.1-flash-lite`, `100` dòng independent human review bởi `Trần Phú Hào` (`86 PASS / 14 CORRECTED / 0 NEEDS_DISCUSSION`, archive `3ef8468`, `independent_valid_rows=100`), live Docker/browser E2E smoke `PASS`, và đã đóng băng `frozen_final: true` + `dataset_sha256` (`cc7a058da5570df773f5540d0aca64488256312029e04a08bd079d07d0382b2f`).
> **Mục tiêu phát hành `v1.2`:** Biến nhánh `CASE_ANALYSIS` từ tiếp nhận/làm rõ thành **phân tích tình huống có bằng chứng, áp dụng quy tắc deterministic version-ready, kiểm chứng đa nguồn provenance (Guardrail v2), và sinh phương án/rủi ro/what-if có điều kiện**.

---

## 1. Tuần 5: Deterministic Evidence Plan + MCP Efficiency (`IMPLEMENTED` offline)

### 1.1 `decision_support/policies.py` — `CaseAnalysisPolicy` riêng biệt
**Tuyệt đối không** tăng `AGENT_MAX_TOOL_CALLS` (vẫn giữ `3` cho `DIRECT_QA`). Tách policy riêng cho `CASE_ANALYSIS`:

```python
@dataclass(frozen=True)
class CaseAnalysisPolicy:
    max_input_length: int = 4000
    max_issues_per_case: int = 4
    max_evidence_items: int = 8
    max_retrieval_calls: int = 4
    max_calculator_calls: int = 2
    max_total_tool_calls: int = 6
    max_context_chars: int = 24000
    max_clarification_questions: int = 3
    tool_timeout_seconds: float = 30.0          # Compose override tương tự agent
    workflow_timeout_seconds: float = 120.0     # Compose override cho CPU
    allow_query_expansion: bool = False         # Bật opt-in chỉ trong allowlist
```

### 1.2 `decision_support/evidence_plan.py` — `EvidencePlan`
- Mọi yêu cầu bằng chứng pháp lý bắt buộc (`required=True`) phải xuất phát **deterministic** từ `IssueRegistry` cho các `RefinedIssue` có trạng thái `ACTIVE` (và tùy chọn thu hồi đọc-thêm giới hạn cho `POSSIBLE`).
- Nếu cho phép LLM hỗ trợ mở rộng câu truy vấn (`query_expansion`), LLM chỉ được gợi ý `query` text cho `search_labor_law` trong allowlist — **không** được xóa/thay đổi nguồn luật bắt buộc hay tự thêm tool ngoài `ToolName`.

```python
class EvidenceItemKind(StrEnum):
    ARTICLE_LOOKUP = "ARTICLE_LOOKUP"
    CLAUSE_LOOKUP = "CLAUSE_LOOKUP"
    HYBRID_SEARCH = "HYBRID_SEARCH"
    CALCULATOR = "CALCULATOR"

class EvidencePlanItem(BaseModel):
    item_id: str                                # VD: "EVI-001"
    issue_code: IssueCode
    kind: EvidenceItemKind
    tool_name: ToolName                         # Allowlist 6 MCP tools hiện có
    arguments: dict[str, str | int | float | bool | None]
    required: bool
    fact_dependencies: tuple[str, ...]          # fact_id được dùng để dựng arguments
    reason_code: str
    priority: int = Field(ge=1, le=100)

class EvidencePlan(BaseModel):
    items: tuple[EvidencePlanItem, ...]
    dropped_due_to_budget: tuple[str, ...] = () # Ghi nhận minh bạch nếu vượt cap
    total_retrieval_calls: int
    total_calculator_calls: int
```

**Deduplication & Ordering:**
- Gộp các `get_article(n)` trùng số Điều giữa nhiều issue (giữ danh sách `issue_codes` hưởng lợi).
- Nếu đã có `get_article(n)` cho cùng Điều trong plan thì không gọi thừa `get_clause(n, k)` (hoặc ngược lại tùy tính tối ưu context).
- Chạy **calculator trước, retrieval sau** (nhất quán với `combined_calculator -> combined_retrieval` của `v1.0`).

### 1.3 Tối ưu MCP Session Reuse / Batching (`agent/mcp_gateways.py` & `mcp_clients/`)
Hiện tại trong `RetrievalMcpGateway.execute()` và `CalculatorMcpGateway.execute()`, **mỗi lần gọi tool lại spawn một subprocess MCP stdio mới** (`async with self.client.session()`). Với `CASE_ANALYSIS` (tối đa 6 calls), spawn lặp lại trên CPU gây tốn thời gian nạp Python + BM25S + BGE-M3 + reranker.
- **Thiết kế đề xuất:** Thêm phương thức `execute_batch(calls: Sequence[PlannedCall])` mở **1 session stdio duy nhất cho mỗi server trong phạm vi 1 request/branch** (đóng sạch ngay khi kết thúc `async with`), vẫn enforce per-call timeout, envelope validation, allowlist env (`huggingface_environment.py`) và sanitized `ToolTrace`.
- **Điều kiện áp dụng:** Phải chạy benchmark so sánh latency trước/sau và giữ nguyên `execute()` đơn lẻ để không ảnh hưởng test/contract `v1.0`.
- **Ghi telemetry:** Lưu `node_timings_ms`, `tool_timings_ms`, `tool_count`, `llm_call_count` (không chứa prompt/secret/raw content).

---

## 2. Tuần 6: Version-ready Decision Rules (`IMPLEMENTED` offline)

### 2.1 `decision_support/rules.py` — Schema `DecisionRule`
Giữ thuần **Python / Pydantic / Enum** (không Drools, Prolog, KG reasoner), nhưng schema đã sẵn sàng cho temporal corpus ở `v2.0`:

```python
class RuleReviewStatus(StrEnum):
    DRAFT = "DRAFT"
    REVIEWED_ACTIVE = "REVIEWED_ACTIVE"
    DEPRECATED = "DEPRECATED"

class VersionedLegalBasis(BaseModel):
    document_id: str
    document_version_id: str                    # v1.2 dùng "labor_law@snapshot-2026-07-10"
    article: int = Field(gt=0)
    clause: int | None = Field(default=None, gt=0)
    point: str | None = None
    source_chunk_id: str
    content_sha256: str                         # 64-hex khớp với LegalChunk.content_sha256
    source_snapshot_date: date

class RuleCondition(BaseModel):
    fact_key: str
    operator: Literal["eq", "ne", "in", "lt", "lte", "gt", "gte", "exists", "absent"]
    expected: str | int | float | bool | tuple[str | int | float | bool, ...] | None = None
    require_explicit: bool = True

class DecisionRule(BaseModel):
    rule_id: str                                # VD: "DS_ART35_2_B_UNPAID_WAGES"
    rule_version: str                           # Semver/revision VD: "1.0.0"
    issue_code: IssueCode
    conditions: tuple[RuleCondition, ...]
    required_facts: tuple[str, ...]
    outcome_code: str
    outcome_summary_vi: str
    caveats_vi: tuple[str, ...]
    legal_basis: tuple[VersionedLegalBasis, ...] # >= 1
    valid_from: date | None = None
    valid_to: date | None = None
    review_status: RuleReviewStatus
```

### 2.2 `decision_support/provenance.py` — Rule/Source Compatibility Gate
- `validate_decision_rules_provenance(rules, canonical_registry)` kiểm tra **100% active rules** (`REVIEWED_ACTIVE`):
  1. `source_chunk_id` tồn tại trong canonical JSONL.
  2. `article`, `clause`, `point` (nếu có trong `point_labels`) khớp chính xác.
  3. **`content_sha256 == canonical_chunk.content_sha256`** (phát hiện ngay nếu nội dung điều luật thay đổi mà rule chưa được review lại!).
  4. `review_status == REVIEWED_ACTIVE` (từ chối chạy rule `DRAFT` hoặc `DEPRECATED`).
- Hợp đồng `check_rule_source_compatibility(rule, provision_version, as_of_date)` được định nghĩa & unit test ngay ở Tuần 6; Tuần 14 (`v2.0`) sẽ nối vào `RuleResolver`.

### 2.3 `decision_support/application.py` & `decision_support/service.py`
- **0 LLM call** trong hàm `apply_decision_rules(refined_issues, facts, calculator_outputs, retrieved_evidence, rules)`.
- Bảo vệ chống critical-fact leakage: double-check `eligible_for_substantive_rule` trước khi evaluate rule (defense in depth).
- Sinh `LegalApplication`:

```python
class ConclusionStrength(StrEnum):
    CONDITIONAL_SUPPORTED = "CONDITIONAL_SUPPORTED" # Đủ facts (nhưng user facts vẫn UNVERIFIED!)
    QUALIFIED_EXCEPTION = "QUALIFIED_EXCEPTION"     # Phụ thuộc điều kiện ngoại lệ (VD: Điều 97.4)
    EXTERNAL_REGULATION_REQUIRED = "EXTERNAL_REGULATION_REQUIRED"
    INSUFFICIENT_FACTS = "INSUFFICIENT_FACTS"
    UNSUPPORTED_SCOPE = "UNSUPPORTED_SCOPE"

class LegalApplication(BaseModel):
    application_id: str                         # VD: "APP-001"
    issue_code: IssueCode
    rule_id: str | None
    rule_version: str | None
    facts_used: tuple[str, ...]                 # fact_id
    evidence_chunk_ids: tuple[str, ...]
    calculator_call_ids: tuple[str, ...] = ()
    outcome_code: str
    conclusion_strength: ConclusionStrength
    assumptions: tuple[str, ...]
    caveats: tuple[str, ...]
    legal_basis: tuple[VersionedLegalBasis, ...]
```

> **Lưu ý ngữ nghĩa quan trọng:** Vì ở `v1.2` mọi `CaseFact` từ người dùng có `verification_status=UNVERIFIED`, kết luận mạnh nhất vẫn là `CONDITIONAL_SUPPORTED` ("nếu các tình tiết bạn nêu là chính xác..."), **không** khẳng định sự kiện là sự thật pháp lý.

---

## 3. Tuần 7: Guardrail v2 (`ClaimVerifierRegistry` + Typed `ProvenanceRef`) (`IMPLEMENTED` offline)

> **Bắt buộc lập ADR trước khi code:** `docs/architecture/adr_guardrail_v2_provenance.md` (dùng template trong [release_checklists_and_templates.md](release_checklists_and_templates.md)).
> **Không viết lại** `CitationGuardrailService` — giữ nguyên và bọc làm verifier chuyên biệt cho `ClaimKind.LEGAL`.

### 3.1 `guardrails/claim_kinds.py`
```python
class ClaimKind(StrEnum):
    FACT = "FACT"
    LEGAL = "LEGAL"
    CALCULATION = "CALCULATION"
    APPLICATION = "APPLICATION"
    OPTION = "OPTION"
    RECOMMENDATION = "RECOMMENDATION"
```

### 3.2 `guardrails/provenance.py` — Discriminated Union `ProvenanceRef`

| Type | `ref_type` literal | Trường định danh bắt buộc | Domain tin cậy |
|---|---|---|---|
| `UserMessageRef` | `"user_message"` | `source_ref`, `fact_id`, `start_offset`, `end_offset`, `quote` | Untrusted (user assertion) |
| `UserDocumentRef` | `"user_document"` | `document_id`, `evidence_id`, `page_or_block`, `extraction_quality`, `quote` | Untrusted (từ Tuần 11) |
| `CanonicalLawRef` | `"canonical_law"` | `chunk_id`, `article_number`, `clause_number`, `point_label`, `content_sha256` | Trusted canonical law |
| `CalculatorRef` | `"calculator"` | `call_id`, `tool_name`, `rule_id`, `result_field` | Deterministic MCP output |
| `DecisionRuleRef` | `"decision_rule"` | `rule_id`, `rule_version`, `application_id` | Deterministic Python rule |

### 3.3 `guardrails/verifier_registry.py` & `guardrails/decision_support.py`

| `ClaimKind` | Verifier | Điều kiện để đạt `SUPPORTED` | Fail-closed khi vi phạm |
|---|---|---|---|
| `FACT` | `FactClaimVerifier` | Trỏ ít nhất 1 `UserMessageRef` (hoặc `UserDocumentRef` ở v1.3) tồn tại trong input turn/case; không tuyên bố fact `UNVERIFIED` là đã xác minh; số/ngày khớp `raw_value`/`normalized_value` | `UNSUPPORTED` |
| `LEGAL` | `LegalCitationClaimVerifier` *(adapter gọi `CitationGuardrailService`)* | Giữ nguyên 3 tầng v1.0 (syntax, canonical existence + membership, reference + numeric + BGE-M3 semantic `>= 0.75`, `0.35–0.75` là `PARTIALLY_SUPPORTED`) | `UNSUPPORTED` / `INSUFFICIENT_CONTEXT` |
| `CALCULATION` | `CalculationClaimVerifier` | Trỏ `CalculatorRef` có trong `tool_trace` thành công (`status="ok"`) + `CanonicalLawRef` provenance; mọi số trong claim khớp output tool | `UNSUPPORTED` |
| `APPLICATION` | `ApplicationClaimVerifier` | Trỏ `DecisionRuleRef` có trong `LegalApplication` + đủ `facts_used` (`UserMessageRef`/`UserDocumentRef`) + `CanonicalLawRef`; `conclusion_strength` không vượt quá mức engine cho phép; không mâu thuẫn `caveats` | `UNSUPPORTED` (**0 unsupported released**) |
| `OPTION` | `OptionClaimVerifier` | Liên kết `DecisionRuleRef` / `CanonicalLawRef`; có `condition`, `risks`, `assumptions` rõ ràng; không khẳng định chắc chắn kết quả | `PARTIALLY_SUPPORTED` / `UNSUPPORTED` |
| `RECOMMENDATION` | `RecommendationClaimVerifier` | Thuộc danh mục bounded action / `next_checks` (thu thập chứng cứ, kiểm tra điều khoản, tham vấn luật sư/cơ quan lao động); đạt **hedging policy** (cấm ngôn từ phán quyết/tư vấn pháp lý độc quyền) | `UNSUPPORTED` |

### 3.4 Quy tắc Narrative Generator
- Narrative generator nhận **duy nhất** các object đã được tính toán & verify (`CaseFact`, `RefinedIssue`, `LegalApplication`, `DecisionOption`, verified evidence chunks).
- Mọi câu trong narrative gắn `TypedClaim(claim_id, kind, text, provenance_refs)`.
- Không cho narrative generator tự tính toán lại, tự thêm số Điều/Khoản mới, hoặc tự thêm citation ngoài tập provenance đầu vào.
- Aggregation toàn cục kế thừa chính sách fail-closed: có bất kỳ `UNSUPPORTED` ở `LEGAL`/`CALCULATION`/`APPLICATION` → chặn phát hành hoặc chỉ xuất phần đã verified với cảnh báo rõ ràng theo policy (với `APPLICATION` unsupported trên gated set: **bắt buộc chặn, released = 0**).

---

## 4. Tuần 8: Options / Risks / What-if + Release `v1.2` (`RELEASE_READY_FROZEN`)

### 4.1 `decision_support/options.py`
```python
class DecisionOption(BaseModel):
    option_id: str                              # VD: "OPT-001"
    issue_code: IssueCode
    condition_vi: str                           # "Nếu hợp đồng là loại 12-36 tháng và không thuộc Điều 35.2..."
    possible_action_vi: str                     # Hành động có thể cân nhắc
    expected_effect_vi: str                     # Hệ quả pháp lý dự kiến theo nguồn luật
    risks_vi: tuple[str, ...]                   # >= 1 rủi ro/lưu ý
    evidence_refs: tuple[ProvenanceRef, ...]    # >= 1
    assumptions_vi: tuple[str, ...]             # Nêu rõ giả định (kể cả fact chưa xác minh)
    next_checks_vi: tuple[str, ...]             # Bước kiểm tra/chuẩn bị tài liệu tiếp theo
```

### 4.2 `decision_support/what_if.py` — Controlled Fact Overrides
```python
class WhatIfOverride(BaseModel):
    fact_key: str
    override_value: str | int | float | bool
    source_ref: str                             # Tham chiếu đúng câu hỏi what-if của người dùng

class WhatIfComparison(BaseModel):
    base_applications: tuple[LegalApplication, ...]
    override_applications: tuple[LegalApplication, ...]
    applied_overrides: tuple[WhatIfOverride, ...]
    changed_outcomes: tuple[str, ...]
    unchanged_assumptions: tuple[str, ...]
```
- **Invariant bắt buộc:** Chỉ ghi đè đúng các `fact_key` người dùng nêu rõ trong yêu cầu what-if; **cấm** tạo assumption ẩn hoặc thay đổi fact gốc của case (so sánh trên bản copy bất biến).

### 4.3 Frontend `v1.2` & Telemetry Release Gate
- Mở rộng `EvidencePanel` (desktop) & `MobileEvidenceSheet` (mobile) hiển thị có cấu trúc:
  1. Sự kiện đã biết (gắn nhãn `Chưa xác minh`) & còn thiếu
  2. Vấn đề pháp lý (`RefinedIssueStatus`)
  3. Căn cứ pháp luật & kết quả tính toán (`CanonicalLawRef`, `CalculatorRef`)
  4. Áp dụng quy tắc (`LegalApplication` + giả định/ngoại lệ)
  5. Phương án cân nhắc, rủi ro & `next_checks` (`DecisionOption`)
  6. Kiểm chứng Guardrail v2 theo từng `ClaimKind`
- Disclaimer cố định nhắc rõ *không phải tư vấn pháp lý / phán quyết*.
- Release `v1.2` đã ghi nhận benchmark CPU live opt-in tại `evaluation/results/decision_support/v1_2/v1_2_live_cpu_benchmark.json` (`gemini-3.1-flash-lite`, `8/8` turns, `p50=15893.099 ms`, `p95=49818.454 ms`, `max_llm_calls=2`, `max_tool_calls=4`) cùng `v1_2_release_verification.json` (**21/21** gates PASS), hoàn tất independent human review 100 dòng (`v1_2_independent_review_packet.csv`: `86 PASS / 14 CORRECTED` bởi `Trần Phú Hào`), vượt live Docker/browser E2E smoke và đóng băng `dataset_sha256` (`cc7a058da5570df773f5540d0aca64488256312029e04a08bd079d07d0382b2f`).
