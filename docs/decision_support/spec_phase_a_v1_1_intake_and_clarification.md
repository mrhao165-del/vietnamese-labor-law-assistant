# Đặc tả Kỹ thuật Giai đoạn A (`v1.1` — Tuần 1–4): Outer Routing, Case Intake, Missing Facts & Refined Issues

> **Trạng thái hoàn tất (`RELEASE_READY_FROZEN_PARTIAL_LIVE_GATES`):** Tuần 1–4 (`v1.1`) đã triển khai hoàn tất, vượt qua toàn bộ cổng offline, ghi nhận independent human review (`Trần Phú Hào`: `10 PASS` dev, `8 PASS / 4 CORRECTED` holdout), đóng băng `dataset_sha256`, vượt live Docker/browser E2E smoke, và đo `--live` `CaseIntake` trên `gemini-3.1-flash-lite` (`candidate_issue_macro_f1=0.9545 PASS`, `critical_issue_recall=1.0 PASS`; strict fact tuple F1 dưới ngưỡng khóa — xem [v1_1_release_notes.md](../releases/v1_1_release_notes.md)). *(Khung đặc tả dưới đây giữ nguyên tài liệu thiết kế theo từng tuần.)*
> **Mục tiêu phát hành `v1.1`:** Đưa nhánh `CASE_ANALYSIS` lên trạng thái tiếp nhận có cấu trúc (*facts + candidate issues → issue-driven missing facts → bounded clarification → refined issues → evidence request skeleton*), trong khi **bảo toàn 100%** hành vi `DIRECT_QA` của `v1.0.0`. Chưa phát hành kết luận áp rule hay recommendation mạnh ở `v1.1`.

---

## 1. Tuần 1 (`IMPLEMENTED` — As-built tại commit `82963b9`)

### Thành phần đã triển khai
- **`RequestMode` & `OuterRequestModeRouter`** (`src/.../agent/mode_routing.py`):
  - Enum: `DIRECT_QA`, `CASE_ANALYSIS`, `OUT_OF_SCOPE`.
  - Thứ tự chạy: `is_clearly_out_of_scope()` → `is_deterministic_direct_qa()` (chặn nếu có `_CASE_ANALYSIS_MARKERS`) → `OpenAIStructuredRequestModeRouter` (`_RequestModeDecision`, `temperature=0`, repair retry theo `agent_structured_output_max_retries`).
  - Lỗi định tuyến ném `RequestModeRoutingError` (`REQUEST_MODE_PROVIDER_UNAVAILABLE | REQUEST_MODE_SCHEMA_INVALID | REQUEST_MODE_TIMEOUT | REQUEST_MODE_PROVIDER_ERROR`).
- **`AssistantService`** (`src/.../agent/assistant_service.py`):
  - Trả `AssistantResult(request_mode: RequestMode | None, agent_result: AgentResult)`.
  - `DIRECT_QA` ủy quyền nguyên vẹn cho `AgentService.run(question, include_trace=include_trace)`.
  - `CASE_ANALYSIS` gọi `CaseGraph.run(question)` → hiện trả `WorkflowStatus.INSUFFICIENT_CONTEXT`, `router_decision="CASE_ANALYSIS_NOT_READY"`, `answer="INSUFFICIENT_VERIFIED_EVIDENCE"`.
  - `OUT_OF_SCOPE` trả `WorkflowStatus.OUT_OF_SCOPE` + `out_of_scope_verifier()`.
  - `RequestModeRoutingError` trả `workflow_verification.status="FAIL"` → `POST /api/v1/chat` trả HTTP `503` (`AGENT_WORKFLOW_UNAVAILABLE`) và **không** persist SQLite.
- **`CaseGraph` skeleton** (`src/.../agent/case_graph.py`): `START -> case_analysis_not_ready -> END`.
- **Wiring:** `api/dependencies.py:get_assistant_service()` & `api/main.py:chat()`.
- **ADR & Baseline:** [adr_decision_support_boundary.md](../architecture/adr_decision_support_boundary.md), [v1_1_week1_baseline.md](../releases/v1_1_week1_baseline.md).

---

## 2. Tuần 2 (`CODE_DONE_LIVE_PENDING` — As-built tại commit `82963b9`)

### Thành phần đã triển khai
- **`decision_support/enums.py`:** `AssertionMode` (`EXPLICIT`, `INFERRED`), `VerificationStatus` (`UNVERIFIED`), `SourceType` (`USER_MESSAGE`).
- **`decision_support/issues.py`:** `IssueCode` (`CONTRACT_TERM`, `EMPLOYEE_UNILATERAL_TERMINATION`).
- **`decision_support/models.py`** (tất cả `extra="forbid"`, `frozen=True`):
  - `CaseIntakeInput(source_text, source_ref="^user_message:[A-Za-z0-9_-]{1,80}$", source_type=USER_MESSAGE)`.
  - `SourceSpan(start_offset >= 0, end_offset > 0, text)` với invariant `end_offset - start_offset == len(text)`.
  - `CaseFact(fact_id="^CF-...", fact_key, fact_type, raw_value, normalized_value, assertion_mode, verification_status, source_type, source_ref, source_span)` với validator:
    1. `raw_value in source_span.text`
    2. `fact_type == "TEMPORAL_EXPRESSION"` ⇒ `normalized_value == raw_value`
    3. Nếu `normalized_value` khớp `^\d{4}-\d{2}-\d{2}$` ⇒ phải xuất hiện nguyên văn trong `raw_value`
  - `CandidateIssue(issue_code: IssueCode)`.
  - `CaseIntakeResult(facts: list[CaseFact] <= 50, candidate_issues: list[CandidateIssue] <= 2)` với validator unique `fact_id` và unique `issue_code`.
- **`decision_support/protocols.py`:** `CaseIntakeExtractor.extract(case_input) -> CaseIntakeResult`.
- **`decision_support/intake.py`:** `OpenAIStructuredCaseIntakeExtractor` (1 structured call/attempt, repair prompt, `temperature=0`) + `validate_case_intake_result()` kiểm tra: khớp `source_type`/`source_ref`, `end_offset <= len(source_text)`, `source_text[start:end] == span.text`, không trùng representation `(fact_key, fact_type, raw_value, source_ref, start_offset, end_offset)`. Fail-closed với `CaseIntakeError` (`CASE_INTAKE_PROVIDER_UNAVAILABLE | CASE_INTAKE_EMPTY_OUTPUT | CASE_INTAKE_SOURCE_INVALID | CASE_INTAKE_SCHEMA_INVALID | CASE_INTAKE_TIMEOUT | CASE_INTAKE_PROVIDER_ERROR`).
- **Evaluation:** `evaluation/case_intake.py`, `scripts/run_case_intake_evaluation.py --live`, `data/evaluation/decision_support/v1_1/case_intake_dev.jsonl` (10 cases: `dsi-dev-001`..`010`), [case_intake_v1_1.md](../evaluation/case_intake_v1_1.md).

### Hạng mục còn mở để khép hoàn toàn Tuần 2
1. Chạy opt-in live evaluation (khi có API key hợp lệ):
   ```powershell
   uv run python scripts/run_case_intake_evaluation.py --live
   ```
   *(Lưu ý: script chỉ in JSON ra stdout, không tự ghi đè protected artifacts.)*
2. Mở rộng & thực hiện human review cho dataset `v1_1` trước bước freeze ở Tuần 4 (hiện `human_validated: false`, `review_status: PENDING`).

---

## 3. Tuần 3 (`IMPLEMENTED`): Issue-driven Missing Facts + Clarification

> **Nguyên tắc bắt buộc:** `MissingFactDetector` **chỉ** chạy sau khi `CaseIntakeResult` đã cung cấp `candidate_issues`. Required facts phải đọc từ `IssueRegistry`, **không** hard-code rải rác trong `agent/` hay `intake.py`.

### 3.1 Module `src/vietnamese_labor_law_assistant/decision_support/issue_registry.py`

#### Contracts đề xuất (`ConfigDict(extra="forbid", frozen=True)`)

```python
class FactCriticality(StrEnum):
    CRITICAL = "CRITICAL"      # Thiếu -> CHẶN rule/calculator, bắt buộc clarify
    IMPORTANT = "IMPORTANT"    # Thiếu -> giảm độ đầy đủ / cần caveat, ưu tiên hỏi sau CRITICAL
    OPTIONAL = "OPTIONAL"      # Bổ trợ ngữ cảnh

class AcceptancePolicy(StrEnum):
    EXPLICIT_ONLY = "EXPLICIT_ONLY"             # Chỉ chấp nhận assertion_mode == EXPLICIT
    EXPLICIT_OR_INFERRED = "EXPLICIT_OR_INFERRED"

class FactRequirement(BaseModel):
    fact_key: str                               # Pattern ^[A-Z][A-Z0-9_]{0,79}$
    accepted_fact_types: tuple[str, ...]        # VD: ("DURATION", "TEXT")
    criticality: FactCriticality
    acceptance_policy: AcceptancePolicy = AcceptancePolicy.EXPLICIT_ONLY
    information_value: int = Field(ge=1, le=100) # Dùng để xếp hạng ưu tiên câu hỏi
    satisfied_by_any_of: tuple[str, ...] = ()   # Tập fact_key thay thế tương đương (nếu có)
    prompt_hint_vi: str                         # Mô tả ngắn phục vụ tạo câu hỏi chuẩn
    requires_exact_value: bool = False          # True -> không chấp nhận TEMPORAL_EXPRESSION mơ hồ

class EvidenceRequirement(BaseModel):
    evidence_id: str
    article_number: int = Field(gt=0)
    clause_number: int | None = Field(default=None, gt=0)
    canonical_chunk_ids: tuple[str, ...]        # Phải xác thực bằng labor_law_clauses.jsonl
    required: bool = True
    description_vi: str

class CalculatorRequirement(BaseModel):
    tool_name: Literal["calculate_notice_period", "calculate_contract_duration"]
    required_fact_keys: tuple[str, ...]
    optional_fact_keys: tuple[str, ...] = ()

class IssueDefinition(BaseModel):
    issue_code: IssueCode
    title_vi: str
    applicability_scope_vi: str
    fact_requirements: tuple[FactRequirement, ...]
    evidence_requirements: tuple[EvidenceRequirement, ...]
    calculator_requirements: tuple[CalculatorRequirement, ...]
    allow_rule_bypass_fact_keys: tuple[str, ...] = ()
    # VD: Với EMPLOYEE_UNILATERAL_TERMINATION, nếu có explicit TERMINATION_SPECIAL_CASE
    # (Điều 35.2 a-g) thì không bắt buộc CONTRACT_TYPE để tính quyền nghỉ không báo trước.
```

#### Ma trận `IssueRegistry` chuẩn cho 2 `IssueCode` hiện có (khớp Điều 20, 35, 97 v1.0)

| `IssueCode` | `fact_key` | `criticality` | `acceptance_policy` | `requires_exact_value` | `info_value` | Ghi chú ánh xạ `calculator/` |
|---|---|---|---|:---:|---:|---|
| `CONTRACT_TERM` | `CONTRACT_TYPE` | `CRITICAL` | `EXPLICIT_ONLY` | `False` | `95` | Ánh xạ `INDEFINITE` / `FIXED_TERM` (có thể thỏa nếu `CONTRACT_DURATION` xác định rõ loại) |
| `CONTRACT_TERM` | `CONTRACT_START_DATE` | `CRITICAL` *(khi tính ngày)* | `EXPLICIT_ONLY` | `True` | `90` | Phục vụ `calculate_contract_duration` (`YYYY-MM-DD`) |
| `CONTRACT_TERM` | `CONTRACT_END_DATE` | `CRITICAL` *(khi tính ngày với `FIXED_TERM`)* | `EXPLICIT_ONLY` | `True` | `90` | Không chấp nhận `"sắp hết hạn"` hay `"cuối tháng sau"` |
| `CONTRACT_TERM` | `CONTRACT_DURATION` | `IMPORTANT` | `EXPLICIT_ONLY` | `False` | `75` | VD `"24 tháng"` — hỗ trợ xác định khung tối đa 36 tháng (Điều 20.1.b) |
| `CONTRACT_TERM` | `CONTRACT_RENEWAL_COUNT` | `OPTIONAL` | `EXPLICIT_ONLY` | `False` | `40` | Ngữ cảnh ký lại hợp đồng (Điều 20.2) |
| `EMPLOYEE_UNILATERAL_TERMINATION` | `CONTRACT_TYPE` | `CRITICAL` *(trừ khi có `TERMINATION_SPECIAL_CASE` Điều 35.2)* | `EXPLICIT_ONLY` | `False` | `95` | `INDEFINITE` / `FIXED_TERM_12_TO_36_MONTHS` / `FIXED_TERM_UNDER_12_MONTHS` (có thể thỏa qua `CONTRACT_DURATION` rõ số tháng) |
| `EMPLOYEE_UNILATERAL_TERMINATION` | `TERMINATION_SPECIAL_CASE` | `IMPORTANT` *(bypass `CONTRACT_TYPE` nếu thuộc Điều 35.2)* | `EXPLICIT_ONLY` | `False` | `92` | Kiểm tra xem có hoàn cảnh Điều 35.2 (a, b, c, d, đ, e, g) không |
| `EMPLOYEE_UNILATERAL_TERMINATION` | `EMPLOYEE_ROLE` | `IMPORTANT` | `EXPLICIT_ONLY` | `False` | `65` | `STANDARD` vs `SPECIAL_OCCUPATION` (Điều 35.1.d — `EXTERNAL_REGULATION_REQUIRED`) |
| `EMPLOYEE_UNILATERAL_TERMINATION` | `FORCE_MAJEURE_WAGE_DELAY` | `CRITICAL` *(chỉ khi `TERMINATION_SPECIAL_CASE == UNPAID_OR_LATE_WAGES`)* | `EXPLICIT_ONLY` | `False` | `88` | Phản ánh ngoại lệ bất khả kháng tại Điều 97 Khoản 4 |

**Canonical provenance gắn sẵn (đã đối chiếu với `calculator/rules.py`):**
- `CONTRACT_TERM`: Điều 20 Khoản 1 → `ll_d0c5f537983c0aad635529f412e426f5`
- `EMPLOYEE_UNILATERAL_TERMINATION`:
  - Điều 35 Khoản 1 → `ll_6af59ba448952c1c927978713d34d984`
  - Điều 35 Khoản 2 → `ll_610e9077fc973dabc980978eb3f3da54`
  - Điều 97 Khoản 4 (khi nợ/chậm lương) → `ll_637097a07e629f3154a38864853c6790`

*(Lưu ý: Đồng bộ tập `fact_key` chuẩn vào `CASE_INTAKE_SYSTEM_PROMPT` hoặc thêm bảng alias tường minh có test; kiểm tra nhất quán với `case_intake_dev.jsonl`: `CONTRACT_DURATION`, `CONTRACT_TYPE`, `CONTRACT_SIGNED_DATE`, `UNPAID_WAGES_AMOUNT`, `UNPAID_WAGES_DURATION`, `EVENT_TIME`, `CONTRACT_EXPIRY_STATEMENT`.)*

### 3.2 Module `src/vietnamese_labor_law_assistant/decision_support/missing_facts.py`

Pure function — **không I/O, không LLM, không clock dependence**.

```python
class MissingFactReason(StrEnum):
    ABSENT = "ABSENT"                             # Không có fact nào khớp
    INFERRED_NOT_ALLOWED = "INFERRED_NOT_ALLOWED" # Có fact nhưng assertion_mode=INFERRED
    NON_EXACT_VALUE = "NON_EXACT_VALUE"           # Có fact nhưng là TEMPORAL_EXPRESSION/không exact
    CONFLICTING_VALUES = "CONFLICTING_VALUES"     # Có >= 2 giá trị xung đột (VD dsi-dev-010: 2 vs 3 tháng)
    CONDITIONAL_TRIGGERED = "CONDITIONAL_TRIGGERED" # Phát sinh do nhánh đặc biệt (VD nợ lương -> hỏi Điều 97.4)

class MissingFactItem(BaseModel):
    issue_code: IssueCode
    fact_key: str
    criticality: FactCriticality
    reason: MissingFactReason
    information_value: int
    related_fact_ids: tuple[str, ...] = ()

class IssueFactStatus(BaseModel):
    issue_code: IssueCode
    satisfied_fact_keys: tuple[str, ...]
    missing_facts: tuple[MissingFactItem, ...]
    has_critical_missing: bool
    eligible_for_substantive_rule: bool           # MUST be False when has_critical_missing is True

class MissingFactReport(BaseModel):
    issue_statuses: tuple[IssueFactStatus, ...]
    missing_facts: tuple[MissingFactItem, ...]    # Đã sắp xếp deterministic theo (-is_critical, -info_value, fact_key)
    requires_clarification: bool
    has_any_eligible_issue: bool

def detect_missing_facts(
    intake: CaseIntakeResult,
    registry: IssueRegistry,
) -> MissingFactReport: ...
```

**Các invariant bắt buộc:**
1. Nếu `intake.candidate_issues` rỗng → `issue_statuses=()`, `requires_clarification=False`, `has_any_eligible_issue=False` (không bịa missing facts khi không có issue!).
2. Nếu một `fact_key` xuất hiện với `>= 2` `normalized_value` khác nhau (như `dsi-dev-010`: `"2 tháng"` và `"3 tháng"`) → **không** tự chọn một giá trị; báo `CONFLICTING_VALUES` và giữ cả hai `fact_id` trong `related_fact_ids`.
3. `eligible_for_substantive_rule` **bắt buộc `False`** bất cứ khi nào có ít nhất 1 `MissingFactItem` với `criticality == CRITICAL` cho issue đó (đảm bảo `critical_fact_leakage == 0`).
4. Với `EMPLOYEE_UNILATERAL_TERMINATION`: nếu có explicit fact xác nhận hoàn cảnh Điều 35.2 (`TERMINATION_SPECIAL_CASE` khác `NONE`) thì `CONTRACT_TYPE` không còn là `CRITICAL`; nếu là `UNPAID_OR_LATE_WAGES` thì tự kích hoạt yêu cầu `FORCE_MAJEURE_WAGE_DELAY` (`CONDITIONAL_TRIGGERED`).

### 3.3 Module `src/vietnamese_labor_law_assistant/decision_support/clarification.py`

Pure function sinh câu hỏi làm rõ có giới hạn (deterministic templates, không giao quyền phát biểu rule cho LLM):

```python
class ClarificationReasonCode(StrEnum):
    MISSING_CRITICAL_FACTS = "MISSING_CRITICAL_FACTS"
    CONFLICTING_FACTS = "CONFLICTING_FACTS"
    AMBIGUOUS_TEMPORAL_VALUE = "AMBIGUOUS_TEMPORAL_VALUE"
    INFERRED_FACT_NEEDS_CONFIRMATION = "INFERRED_FACT_NEEDS_CONFIRMATION"
    SPECIAL_EXCEPTION_QUALIFICATION = "SPECIAL_EXCEPTION_QUALIFICATION"

class ClarificationQuestion(BaseModel):
    fact_key: str
    issue_codes: tuple[IssueCode, ...]
    reason_code: ClarificationReasonCode
    priority: int
    question_vi: str

class ClarificationPlan(BaseModel):
    requires_clarification: bool
    reason_code: ClarificationReasonCode | None
    fields_needed: tuple[str, ...]
    questions: tuple[ClarificationQuestion, ...]  # len <= max_questions_per_round (mặc định 3)
    formatted_message_vi: str | None              # Cấm chứa kết luận "được/không được"

def build_clarification_plan(
    report: MissingFactReport,
    *,
    previously_asked_fact_keys: frozenset[str] = frozenset(),
    max_questions_per_round: int = 3,
) -> ClarificationPlan: ...
```

**Quy tắc gộp & chống trùng:**
- Nếu cả `CONTRACT_TERM` và `EMPLOYEE_UNILATERAL_TERMINATION` cùng thiếu `CONTRACT_TYPE` → **gộp thành 1 câu hỏi duy nhất**, `issue_codes=(CONTRACT_TERM, EMPLOYEE_UNILATERAL_TERMINATION)`.
- Bỏ qua các `fact_key` nằm trong `previously_asked_fact_keys` (trừ khi phát sinh `CONFLICTING_VALUES` mới ở lượt hiện tại) để giữ `duplicate_question_rate <= 0.02`.
- Sắp xếp theo: `CRITICAL` trước `IMPORTANT`, số issue dùng chung nhiều hơn trước, `information_value` cao hơn trước, tie-break theo `fact_key` alphabet.
- Cắt tối đa `max_questions_per_round` (mặc định `3`).
- `formatted_message_vi` luôn giữ văn phong trung lập, **không** chứa từ khóa khẳng định kết luận pháp lý hay số ngày báo trước tính sẵn.

### 3.4 Bộ test offline & evaluator Tuần 3
- `tests/unit/decision_support/test_issue_registry.py`: xác nhận mọi `canonical_chunk_ids` tồn tại trong `data/processed/labor_law_clauses.jsonl`, unique keys, không thiếu `IssueCode`.
- `tests/unit/decision_support/test_missing_facts.py`: test đủ 5 `MissingFactReason`, bypass Điều 35.2, trigger Điều 97.4, multi-issue, empty issue, conflict `dsi-dev-010`, temporal expression `dsi-dev-005`, `INFERRED` rejection.
- `tests/unit/decision_support/test_clarification.py`: gộp trùng multi-issue, anti-duplicate với `previously_asked_fact_keys`, giới hạn `max_questions_per_round`, xác nhận không chứa kết luận sớm.
- `src/.../evaluation/case_missing_facts.py` + `tests/unit/evaluation/test_case_missing_facts.py`: tính `missing_fact_precision`, `missing_fact_recall`, `duplicate_question_rate`, `critical_fact_leakage`.

---

## 4. Tuần 4 (`CODE_DONE_LIVE_PENDING`): Refined Issues, Nối `CaseGraph` v1.1 & Release `v1.1`

### 4.1 Mở rộng `decision_support/issues.py`

```python
class RefinedIssueStatus(StrEnum):
    ACTIVE = "ACTIVE"                     # Đủ critical facts, thỏa scope áp dụng
    POSSIBLE = "POSSIBLE"                 # Đang thiếu fact hoặc có conflict/inferred
    RESOLVED_OUT = "RESOLVED_OUT"         # Fact xác nhận rõ không áp dụng issue này
    UNSUPPORTED_SCOPE = "UNSUPPORTED_SCOPE" # Nằm ngoài phạm vi hỗ trợ (VD: nghề đặc thù cần NĐ Chính phủ)

class RefinedIssue(BaseModel):
    issue_code: IssueCode
    status: RefinedIssueStatus
    supporting_fact_ids: tuple[str, ...]
    missing_fact_keys: tuple[str, ...] = ()
    rationale_code: str
```

### 4.2 Finite `CaseGraph` Topology `v1.1` (`src/.../agent/case_graph.py`)

```mermaid
flowchart LR
    S(["START"]) --> N["normalize_input"]
    N --> I["case_intake (CaseIntakeExtractor)"]
    I -->|"error"| FC["fail_closed (INSUFFICIENT_CONTEXT)"]
    I -->|"no candidate issues"| NI["no_supported_issues (INSUFFICIENT_CONTEXT)"]
    I -->|"has issues"| MF["detect_missing_facts (pure)"]
    MF -->|"requires_clarification"| CL["build_clarification (CLARIFICATION_REQUIRED)"]
    MF -->|"critical facts complete"| RI["refine_issues (pure)"]
    RI --> ES["evidence_request_skeleton (no recommendation yet)"]
    FC --> E(["END"])
    NI --> E
    CL --> E
    ES --> E
```

- **Đồ thị vẫn hoàn toàn hữu hạn** (không có cạnh quay lui). Vòng clarification thứ 2 diễn ra ở lượt HTTP request tiếp theo của người dùng.
- Chưa phát hành legal conclusion/recommendation ở `v1.1`: nhánh `evidence_request_skeleton` chỉ tóm tắt **facts đã biết (`UNVERIFIED`)**, **refined issues**, và **danh sách căn cứ dự kiến cần tra cứu** (sẽ thực thi ở Tuần 5 `v1.2`).
- Nhánh `intake` fail (provider unavailable / schema invalid / source span mismatch / timeout) → fail-closed an toàn, không leak exception.

### 4.3 Cập nhật API & Frontend (Tuần 4)
1. **Backend `api/chat_models.py` & `api/public_mapper.py`:** Thêm trường tùy chọn additive (tương thích ngược `v1.0`!) hoặc đặt trong `metadata` cho `request_mode`, `case_summary` (`known_facts`, `missing_facts`, `candidate_issues`, `refined_issues`, `fields_needed`). Không thay đổi field nào của `DIRECT_QA`.
2. **Frontend `frontend/src/api/types.ts`:**
   - Thêm `'CASE_ANALYSIS'` vào union type `Route`.
   - Khai báo type `CaseSummary` tương ứng.
3. **Frontend `frontend/src/api/client.ts`:**
   - Đồng bộ `timeoutMs` từ `100_000` (100s) lên phù hợp với `AGENT_WORKFLOW_TIMEOUT_SECONDS` / `proxy_read_timeout` (tối đa `300_000` ms, có thể cấu hình qua hằng số rõ ràng + hiển thị cảnh báo nếu request CPU chậm).
4. **Frontend UI:**
   - Badge Mode trên message/header: **Tra cứu điều luật** (`DIRECT_QA`) vs **Phân tích tình huống** (`CASE_ANALYSIS`) — tự động theo backend, **không** bắt người dùng phải chọn thủ công.
   - Hiển thị gọn trong `EvidencePanel` / `MessageBubble`: *Sự kiện đã ghi nhận (chưa xác minh)*, *Vấn đề sơ bộ / đã lọc*, *Thông tin còn thiếu*.
5. **Frontend tests:** Thêm Vitest + React Testing Library (hoặc Playwright mocked) kiểm thử tối thiểu 4 luồng: Mode badge, clarification state, direct-QA regression, error/timeout state.
   - *(Lưu ý lockfile: Cập nhật `frontend/package-lock.json` sẽ làm đổi hash so với `evaluation/results/week12/final_release_manifest.json` — phải áp dụng quy tắc Mục 5.4 của [rules_and_governance.md](rules_and_governance.md): giữ nguyên manifest lịch sử v1.0, tạo release manifest `v1.1` riêng.)*

### 4.4 Đóng băng `v1.1` Evaluation & Release Report
- Hoàn tất human review 100% dataset `data/evaluation/decision_support/v1_1/` (phân tách dev/holdout rõ ràng, bao phủ single-issue, multi-issue, no-issue, money, exact date, ambiguous time, conflict, paraphrase, incomplete, adversarial).
- Khóa ngưỡng `v1_1` trong [thresholds_registry.json](thresholds_registry.json) (`locked: true`) **trước** khi chạy holdout.
- Ghi kết quả vào `evaluation/results/decision_support/v1_1/` kèm SHA-256 checksum & release report.
