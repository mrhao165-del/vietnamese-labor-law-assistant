# Staging Legal Imports (`data/staging/`)

> **Trạng thái tin cậy:** `UNAPPROVED` (không thuộc canonical index).

Mọi văn bản hoặc phiên bản văn bản pháp luật mới ở Giai đoạn D (`v2.0+`) bắt buộc đi qua thư mục staging tạm theo đúng [data_governance_policy.md](../docs/decision_support/data_governance_policy.md):

1. Drop nguồn DOCX + `source_metadata.json` vào `data/staging/<import_id>/`.
2. Chạy `LegalDocumentParser` + `validate_ingestion` + `stage_legal_document_import` để sinh `validation_report.json`, `change_report.json` (gồm danh sách rule `calculator/` & `decision_support/` bị thay đổi `content_sha256`) và mẫu `manual_review_worksheet.csv`.
3. Hoàn tất rà soát thủ công độc lập (`review_status=APPROVED`, timezone ISO-8601, không AI reviewer) rồi mới promote append-only vào canonical registry v2 qua `promote_staged_import`.

Toàn bộ dữ liệu import tạm bên dưới `data/staging/` được cấu hình ignore trong `.gitignore` và `.dockerignore`; chỉ tệp `README.md` này được lưu trong Git.
