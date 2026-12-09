# ADR / Compatibility Spike: Đánh giá MCP Spec 2026-07-28 & Chiến lược Migration SDK

## Status

Accepted — Spike Complete as of 2026-12-08 (Defer MCP SDK / Transport Migration to a Dedicated Post-`v2.0` PR; **prohibited** from mixing into Case Analysis / Hardening feature PRs).

## Context

- Theo [spec_phase_d_v2_0_temporal_corpus_and_hardening.md](../decision_support/spec_phase_d_v2_0_temporal_corpus_and_hardening.md) §3.5 và [roadmap_16_weeks.md](../decision_support/roadmap_16_weeks.md), Tuần 15 yêu cầu thực hiện một spike kỹ thuật **tách biệt** đánh giá mức độ tương thích của kiến trúc MCP hiện tại trước sự tiến hóa của chuẩn **Model Context Protocol (spec 2026-07-28)** theo hướng stateless / no-handshake core.
- **Hiện trạng mã nguồn thực tế đang sử dụng `mcp==1.28.1` (`pyproject.toml`: `mcp>=1.28.1,<2`):**
  1. Hai stdio MCP servers chạy qua `FastMCP` (`mcp.server.fastmcp.FastMCP`) và `server.run(transport="stdio")`:
     - [legal_retrieval/server.py](../../src/vietnamese_labor_law_assistant/mcp_servers/legal_retrieval/server.py) (`search_labor_law`, `get_article`, `get_clause`, `get_document_metadata`).
     - [legal_calculator/server.py](../../src/vietnamese_labor_law_assistant/mcp_servers/legal_calculator/server.py) (`calculate_notice_period`, `calculate_contract_duration`, `calculate_probation_terms`).
  2. Hai MCP clients chạy qua `mcp.client.stdio.stdio_client` + `mcp.ClientSession`:
     - [mcp_clients/legal_retrieval.py](../../src/vietnamese_labor_law_assistant/mcp_clients/legal_retrieval.py) và [mcp_clients/legal_calculator.py](../../src/vietnamese_labor_law_assistant/mcp_clients/legal_calculator.py) mở subprocess stdio, **bắt buộc** gọi `await session.initialize()`, dùng `session.list_tools()` / `session.call_tool(..., arguments=..., read_timeout_seconds=...)`, và kiểm chứng nghiêm ngặt `result.structuredContent` + `result.isError != (not parsed.ok)` đối với Pydantic `ToolResponse[T]`.
  3. Cô lập biến môi trường child process nghiêm ngặt qua [huggingface_environment.py](../../src/vietnamese_labor_law_assistant/mcp_clients/huggingface_environment.py) (chỉ allowlist `HF_*`, `QDRANT_*`, tuyệt đối không truyền `OPENAI_API_KEY`, `PUBLIC_JWT_SIGNING_KEY`, hay `PUBLIC_AUTH_SECRET`).
  4. Tuần 5 (`v1.2`) đã bổ sung tái sử dụng session trong 1 lượt `CASE_ANALYSIS` qua `execute_batch()` trên [mcp_gateways.py](../../src/vietnamese_labor_law_assistant/agent/mcp_gateways.py) (đo kiểm qua [benchmark_mcp_session_reuse.py](../../scripts/benchmark_mcp_session_reuse.py)), giảm chi phí spawn subprocess & warm model đáng kể trong kiến trúc synchronous bounded.
- **Ràng buộc bất biến (`v1.0–v2.0`):**
  - Mọi tool contract phải giữ `ToolResponse[T]` (`extra="forbid"`, `isError` khớp `!ok`).
  - Không thay đổi khóa dependency `uv.lock` / `pyproject.toml` trong Tuần 15 và không tạo thêm MCP server thứ 3 cho `decision_support`.
  - Theo [rules_and_governance.md](../decision_support/rules_and_governance.md) §2 & §7, cấm trộn MCP SDK upgrade vào feature PR.

## Decision

1. **Giữ nguyên `mcp>=1.28.1,<2` + Stdio Stateful Session (`session.initialize()` + `execute_batch()`) qua hết `v2.0` (Tuần 15–16):**
   - Với mô hình triển khai local & single-service hiện tại, mỗi lượt `Direct-QA` (`max_tool_calls <= 3`) hoặc `CASE_ANALYSIS` (`execute_batch()` tái dùng session) chỉ giao tiếp nội bộ giữa `AgentService`/`CaseGraph` và 2 server stdio trên cùng host. Subprocess stdio kết hợp `select_retrieval_mcp_environment()` mang lại biên cách ly env/process tốt hơn HTTP server mở cổng nội bộ.
   - Chuẩn bị sẵn bề mặt táchtransport sạch cho tương lai bằng việc giữ toàn bộ nghiệp vụ ở core (`retrieval/`, `calculator/`) và giới hạn chi tiết giao thức MCP trong đúng 2 adapter `mcp_servers/*` & `mcp_clients/*`.
2. **Đánh giá tác động kỹ thuật từ MCP Spec 2026-07-28 (Stateless / No-Handshake Core):**
   - **Handshake (`initialize`) & Session State:** Spec 2026-07-28 tối giản/loại bỏ yêu cầu stateful `initialize()` cho chế độ stateless request-response (đặc biệt trên HTTP/Streamable HTTP), giảm 1–2 round-trip khi gọi tool đơn lẻ không tái dùng session. Tuy nhiên trên stdio với model `BAAI/bge-m3` + `bge-reranker-v2-m3` nặng hàng trăm MB–GB, chi phí chính nằm ở khởi tạo process + nạp model (~vài giây) chứ không phải ~2ms `session.initialize()`, vì vậy giữ tiến trình sống / session reuse (`execute_batch()`) vẫn quan trọng hơn bỏ `initialize()`.
   - **Structured Outputs & `isError`:** Contract `structuredContent` + `ToolResponse[T]` đang dùng tương thích cao với định hướng typed JSON schema của MCP hiện đại; khi nâng SDK cần kiểm tra tương thích của `FastMCP.call_tool` trả `(text, structuredContent)` và giữ nguyên kiểm tra `result.isError == (not parsed.ok)`.
   - **Security Boundary:** Nếu về sau chuyển sang stateless HTTP transport (`Streamable HTTP` thay cho stdio), bắt buộc giữ bind `127.0.0.1` nội bộ hoặc mTLS/HMAC internal token tách biệt hoàn toàn với JWT public API để tránh SSRF/sidecar bypass.
3. **Điều kiện tiên quyết để mở PR Migration MCP riêng sau `v2.0`:**
   - Phát hành chính thức SDK ổn định tương ứng `spec 2026-07-28` được kiểm chứng tương thích `pyproject.toml` (`Python 3.11`).
   - Có phê duyệt cập nhật lockfile tương tự tiền lệ [release_checklists_and_templates.md](../decision_support/release_checklists_and_templates.md).
   - Có benchmark so sánh p50/p95 giữa stdio session reuse và stateless transport trên cả Direct-QA (Tuần 7/9) lẫn Case Analysis batch (`benchmark_mcp_session_reuse.py`).

## Alternatives Considered

- **Phương án 1 — Nâng cấp ngay SDK `mcp` lên nhánh v2/alpha trong Tuần 15:** *Bị loại* vì vi phạm quy tắc tách biệt PR spike, làm thay đổi `pyproject.toml` / `uv.lock` ngoài phạm vi hardening, và gây rủi ro phá vỡ hai production stdio demo Tuần 7–8 trước khi đóng holdout Tuần 16.
- **Phương án 2 — Viết lớp tự triển khai JSON-RPC stdio không dùng SDK `mcp`:** *Bị loại* vì tự phát minh lại giao thức chuẩn, tăng nợ bảo trì và đánh mất tương thích Inspector/MCP ecosystem.

## Safety, Failure Semantics & Non-goals

- **Fail-closed contract không đổi:** Mọi lỗi timeout (`timeout_seconds`), schema không khớp `ToolResponse[T]`, `structuredContent is None`, hoặc lệch `isError != (not parsed.ok)` tiếp tục ném `McpProtocolError` và map thành `TOOL_ERROR` / `INSUFFICIENT_CONTEXT` trong agent.
- **Non-goals trong Tuần 15:** Spike này không sửa code runtime MCP, không thêm dependency mới, không triển khai Streamable HTTP server và không thay đổi `agent/mcp_gateways.py`.

## Verification & Rollback Plan

- **Verification hiện hành (giữ ổn định SDK 1.28.1):**
  - Hai production stdio demo Tuần 7 & Tuần 8 trong `run_project_quality_gate.py` đều phải chạy `PASS`.
  - Mọi unit test trong `tests/unit/mcp_servers/`, `tests/unit/mcp_clients/` và [test_week14_temporal_retrieval_and_rules.py](../../tests/integration/test_week14_temporal_retrieval_and_rules.py) tiếp tục PASS offline.
- **Rollback cho PR migration tương lai:** Vì protocol details chỉ khu trú tại `mcp_servers/*/server.py` và `mcp_clients/*.py` (cùng khóa lockfile `uv.lock`), rollback chỉ cần revert đúng PR migration SDK mà không ảnh hưởng tới `retrieval/`, `calculator/`, `decision_support/`, `guardrails/`, hay `agent/`.
