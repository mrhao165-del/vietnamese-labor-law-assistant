# Chính sách Quản trị Dữ liệu Pháp lý & Evaluation Datasets

> **Phạm vi:** Quản trị toàn bộ vòng đời dữ liệu từ snapshot `v1.0.0` (bất biến) đến multi-document temporal corpus `v2.0`, user uploads `v1.3`, và evaluation datasets `v1.1 → v2.0`.
> **Nguyên tắc nền:** **Canonical registry là nguồn sự thật pháp lý**; Qdrant và BM25S chỉ là retrieval indexes được dựng lại được từ canonical registry.

---

## 1. Phân loại dữ liệu & Mức bảo vệ

| Lớp dữ liệu | Đường dẫn | Mức tin cậy | Khả năng ghi/sửa | Kiểm tra bảo vệ |
|---|---|---|---|---|
| **Canonical Source v1.0** | `data/raw/` (`labor_law.docx`, `source_metadata.json`) | **Trusted** | **Bất biến (Protected)** | `scan_protected_diff.py`, `validate_frozen_evidence_bytes.py` |
| **Canonical Processed v1.0** | `data/processed/` (682 chunks, 220 articles, `bm25s_underthesea`, reports/manifests) | **Trusted** | **Bất biến (Protected)** | SHA-256 khóa trong `final_release_manifest.json` |
| **Historical Eval & Results v1.0** | `data/evaluation/labor_law_eval_v1*`, `week9_*`, `week10_*`, `evaluation/results/` | **Trusted (Evidence)** | **Bất biến (Protected)** | `scan_protected_diff.py`, `validate_week12_release.py` |
| **Staging Legal Imports (v2.0)** | `data/staging/<import_id>/` *(tạo ở Tuần 13)* | **Unapproved** | Chỉ đọc/ghi qua script staging | Cấm nạp thẳng vào production retrieval index |
| **Canonical Registry v2 (v2.0)** | `data/processed/v2/` *(tạo ở Tuần 13, không đè v1.0)* | **Trusted** | Append-only version (không overwrite version cũ) | Checksum + manual review gate |
| **Eval Datasets `v1.1+` (Dev)** | `data/evaluation/decision_support/<release>/*_dev.jsonl` | **Authoring** | Có thể sửa trong lúc phát triển khi `frozen_final: false` | Schema validator (Pydantic `extra="forbid"`) |
| **Eval Datasets `v1.1+` (Frozen/Holdout)** | `data/evaluation/decision_support/<release>/*_holdout.jsonl` | **Evidence** | **Bất biến sau khi freeze** (`frozen_final: true`) | SHA-256 ghi vào `thresholds_registry.json` & release manifest |
| **Mutable Runtime DB** | `data/runtime/app.sqlite3` (hoặc `/runtime/app.sqlite3` trong Docker) | **Operational** | Ghi ở runtime qua Alembic-managed schema | Git-ignored & Docker-context-ignored |
| **User Uploaded Documents (v1.3)** | Thư mục `safe_temp_root` ngoài `data/processed/` | **Untrusted** | Tạo theo UUID, xóa cascade khi xóa case | Git-ignored; không bao giờ ghi vào canonical index |

---

## 2. Quy trình Import & Phê duyệt Văn bản Pháp luật mới (Tuần 13+)

Không một văn bản hoặc phiên bản mới nào được đi thẳng vào canonical corpus hoặc Qdrant/BM25S production. Mọi import bắt buộc đi qua **6 cổng tuần tự**:

1. **Staging Drop (`data/staging/<import_id>/`):**
   - Lưu file gốc (DOCX), ghi raw SHA-256, điền `source_metadata.json` đầy đủ (`document_id`, `document_number`, `title`, `authority`, `document_type`, `promulgated_at`, `effective_from`, `effective_to`, `consolidated_at`, `source_url`, `data_snapshot_date`).
   - Thiếu `document_number` / `authority` / `effective_from` → từ chối kích hoạt chế độ `"current law"` resolution.
2. **Parse & Structural Validation:**
   - Parse deterministic theo thứ tự XML, sinh `LegalDocumentVersion`, `LegalProvision`, `LegalProvisionVersion` và version-specific `chunk_id` (`llv2_...`).
   - Kiểm tra 0 empty chunk, 0 duplicate `chunk_id`, 0 collision với bất kỳ version nào đã có, ghi `validation_report.json` (status phải `PASS` hoặc giải trình hết `REVIEW` warnings).
3. **Lineage & Change Report:**
   - Tự động sinh báo cáo diff so với version trước (`added_provisions`, `amended_provisions`, `repealed_provisions`, `unchanged_provisions`, kèm danh sách `DecisionRule` / `CalculatorRule` bị ảnh hưởng `content_sha256`!).
4. **Human Manual Review Gate:**
   - Xuất worksheet kiểm tra thủ công (kế thừa chuẩn `ingestion/manual_review.py`: `review_id`, `human_decision`, `reviewer_name`, `reviewer_role`, `reviewed_at` có timezone ISO-8601, `evidence_note`).
   - Ghi nhận checksum CSV review vào validation report. Không dùng AI làm `independent_human_reviewer`.
5. **Canonical Promotion (Append-only):**
   - Promote vào canonical registry v2 với `review_status = APPROVED`.
   - Đánh dấu version cũ `effective_to` / `status = SUPERSEDED` (hoặc `PARTIALLY_AMENDED`) bằng metadata mới — **tuyệt đối không xóa hay ghi đè text/chunks của version cũ**.
6. **Index Build & Rule Compatibility Audit:**
   - Rebuild/upsert Qdrant (payload indexes temporal) và BM25S Underthesea, ghi manifest có SHA-256.
   - Chạy kiểm tra tương thích rule/source (`RuleResolver`): mọi rule có `content_sha256` lệch sẽ bị vô hiệu hóa cho version mới (`RULE_VERSION_UNAVAILABLE`) cho đến khi được review và cập nhật phiên bản rule mới.

---

## 3. Quy ước Namespace & Kỷ luật Evaluation Datasets (`v1.1 → v2.0`)

```text
data/evaluation/
├── labor_law_eval_v1.jsonl              # FROZEN v1.0 (60 câu: 42 dev / 18 test) — KHÔNG SỬA
├── week9_agent_eval_v1.jsonl            # FROZEN v1.0 (40 cases) — KHÔNG SỬA
├── week10_guardrail_cases.jsonl         # FROZEN v1.0 (40 cases, 22 categories) — KHÔNG SỬA
└── decision_support/
    ├── v1_1/                            # ĐÃ CÓ case_intake_dev.jsonl (10 cases, dev)
    ├── v1_2/                            # PLANNED (evidence, rules, guardrail v2, options/what-if)
    ├── v1_3/                            # PLANNED (case memory, timeline, document & upload security)
    └── v2_0/                            # PLANNED (temporal multi-doc, rule sync, adversarial suite)

evaluation/results/
├── week2..week12/                       # FROZEN v1.0 — KHÔNG SỬA
└── decision_support/
    ├── v1_1/                            # Frozen predictions, metrics, manifest, report v1.1
    ├── v1_2/                            # Frozen evidence v1.2
    ├── v1_3/                            # Frozen evidence v1.3
    └── v2_0/                            # Frozen evidence v2.0
```

### Quy tắc đánh giá bắt buộc cho mỗi dataset `v1.1+`
- **Tách `dev` và `holdout`:** Chỉ tune prompt/rules trên `dev`. Tập `holdout` chỉ chạy chấm sau khi đã khóa (`LOCKED`) ngưỡng trong [thresholds_registry.json](thresholds_registry.json).
- **Siêu dữ liệu bắt buộc (`metadata.json`):** `dataset_id`, `dataset_version`, `purpose`, `frozen_final`, `human_validated`, `review_status`, `dataset_sha256` (khi freeze), `source_chunks_sha256`, `record_requirements`, và `live_evaluation.status`.
- **Phân biệt AI-assisted vs Independent Human Review:** Kế thừa chính sách từ `src/vietnamese_labor_law_assistant/evaluation/review_policy.py` — loại trừ các marker máy/AI (`AI_REVIEWER_MARKERS`) và tự duyệt (`project author`) khỏi chứng cứ *independent human review*.
- **Tính minh bạch lỗi:** Không xóa record khó hoặc sửa ground truth sau khi thấy model sai để làm đẹp metric. Nếu phát hiện lỗi nhãn thực sự, ghi review packet `CORRECTED` kèm bằng chứng canonical và lưu bản sao lưu archive trước khi cập nhật.

---

## 4. Quy tắc Quyền riêng tư & Lưu giữ dữ liệu Runtime

- **Hội thoại & Case Memory:** Có thể chứa thông tin cá nhân thực tế (tên, mức lương, ngày ký hợp đồng, tranh chấp). Người dùng có thể xóa cuộc trò chuyện (`DELETE /api/v1/conversations/{id}`) và xóa case (từ Tuần 9) với `ON DELETE CASCADE`.
- **Tài liệu đính kèm (Tuần 11+):** Hỗ trợ xóa tức thời theo yêu cầu và dọn theo `retention_expires_at` (nếu cấu hình). Không sao lưu raw upload vào Git, Docker image hoặc log JSON.
- **Backup & Restore (Tuần 15+):** Chỉ thực hiện backup vào thư mục ngoài repository (ignored), mã hóa/phân quyền phù hợp nếu triển khai `public` profile.
