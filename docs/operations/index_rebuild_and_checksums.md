# Runbook: Index Rebuild, Checksums & Readiness (`v1.0` Locked & `v2.0` Staging)

> **Nguyên tắc bất biến:** Không thay đổi cấu hình retrieval đã khóa `R2_H2_C10_O5_L512_B1` (`BAAI/bge-m3`, Qdrant + BM25S Underthesea, `candidate_k=10`, `top_k=5`, `BAAI/bge-reranker-v2-m3`, `max_length=512`, `batch_size=1`) và không sửa/ghi đè [labor_law_clauses.jsonl](../../data/processed/labor_law_clauses.jsonl) (682 chunks `v1.0`). Xem [rules_and_governance.md](../decision_support/rules_and_governance.md).

---

## 1. Kiểm chứng Checksum hiện hữu trước khi phục vụ

1. Kiểm tra toàn bộ artefact đóng băng `v1.0–v1.2`:
   ```powershell
   .\.venv\Scripts\python.exe scripts\validate_frozen_evidence_bytes.py
   ```
   Yêu cầu bắt buộc: `failed=0` (`data/raw/labor_law.docx`, `data/processed/labor_law_clauses.jsonl`, các tệp benchmark tuần 4–5 và manifest đều khớp SHA-256).
2. Kiểm tra `/ready` khi API khởi chạy:
   - Xác nhận đồng thời `settings_valid`, `qdrant_ready`, `embedding_ready`, `llm_configured`, `guardrail_semantic`, `runtime_database`, và (nếu `DEPLOYMENT_PROFILE=public`) `public_auth_configured` đều `true`.

---

## 2. Quy trình Rebuild Dense Index (Qdrant `BAAI/bge-m3`)

1. Chạy dry-run kiểm tra số lượng chunk và giới hạn token (`embedding_max_length=1024`, `long_chunk_policy=error`) với [index_dense.py](../../scripts/index_dense.py):
   ```powershell
   .\.venv\Scripts\python.exe scripts\index_dense.py --dry-run --device cpu
   ```
2. Rebuild chính thức vào Qdrant (`local` hoặc `remote` HTTP):
   ```powershell
   .\.venv\Scripts\python.exe scripts\index_dense.py --qdrant-mode local --device cpu --recreate
   ```
   - Với Docker Compose (`remote` Qdrant service `http://qdrant:6333`), dịch vụ `qdrant-index-bootstrap` trong [compose.yaml](../../compose.yaml) dùng `--skip-if-indexed` và `--device cpu`.
3. Xác nhận `embedding_validation_report.json` có `over_limit_count == 0` và `dense_index_manifest.json` ghi nhận `source_jsonl_sha256` khớp [labor_law_clauses.jsonl](../../data/processed/labor_law_clauses.jsonl).

---

## 3. Quy trình Rebuild Lexical Index (`BM25S Underthesea`)

1. Kiểm tra dry-run tokenizer Underthesea qua [index_bm25s.py](../../scripts/index_bm25s.py):
   ```powershell
   .\.venv\Scripts\python.exe scripts\index_bm25s.py --tokenizer underthesea --dry-run
   ```
2. Rebuild có chủ đích (`--rebuild`):
   ```powershell
   .\.venv\Scripts\python.exe scripts\index_bm25s.py --tokenizer underthesea --rebuild
   ```
3. Đối chiếu output JSON: `count == 682`, `unique_chunk_count == 682`, `tokenizer_name == "underthesea"`, `source_jsonl_sha256` khớp với chunk JSONL chuẩn, và lưu `manifest_sha256` phục vụ audit hoặc [backup_restore.md](backup_restore.md).

---

## 4. Quy trình Promotion Văn bản Multi-Version (`v2.0` Staging)

Khi bổ sung văn bản mới hoặc phiên bản sửa đổi (`v2.0`), cấm nạp thẳng vào index chính trước khi qua 6 cổng staging của [stage_legal_document_v2.py](../../scripts/stage_legal_document_v2.py):

1. Chạy `bootstrap-v1` để đưa snapshot `v1.0` vào registry `v2` (chế độ đọc legacy vẫn giữ nguyên 682 chunks).
2. Chạy `stage` vào `data/staging/` để sinh báo cáo thay đổi checksum & tác động lên rule (`DecisionRule` / `CalculatorRule`).
3. Hoàn tất human review trong CSV staging (**không** chấp nhận reviewer AI/bot hay trạng thái khác `APPROVED`).
4. Chạy `promote` chỉ khi cả 6 cổng validation + checksum + review đều pass, sau đó re-index với payload temporal `[effective_from, effective_to)` và kiểm chứng parity bằng [verify_v2_0_week14_temporal_retrieval.py](../../scripts/verify_v2_0_week14_temporal_retrieval.py).
