# Runbook: Backup & Restore (`SQLite WAL`, Uploads, BM25S & Qdrant)

> **Phạm vi:** Hướng dẫn sao lưu và khôi phục an toàn ở chế độ `local` và `public` single-service (Tuần 15 — `v2.0` Production Hardening). Cấm sao chép trực tiếp tệp SQLite đang chạy khi đang ghi ở chế độ `WAL` nếu chưa qua SQLite Online Backup API.

---

## 1. Thành phần dữ liệu cần sao lưu

| Thành phần | Đường dẫn mặc định (`local` / Docker) | Cơ chế sao lưu an toàn | Kiểm chứng sau khôi phục |
|---|---|---|---|
| **Runtime SQLite (10 bảng Case Memory + `conversations`)** | `data/runtime/app.sqlite3` / `/runtime/app.sqlite3` | Python `sqlite3.Connection.backup()` + `PRAGMA wal_checkpoint(TRUNCATE)` ([backup_restore.py](../../src/vietnamese_labor_law_assistant/api/backup_restore.py)) | `PRAGMA integrity_check == ok`, `PRAGMA foreign_key_check == []`, revision `0003_conversation_owner_id`, trigger `trg_case_fact_revisions_append_only`, đếm 10/10 bảng khớp manifest |
| **Tệp đính kèm case (`case_documents`)** | `data/runtime/uploads` / `/runtime/uploads` | Sao chép sau SQLite backup, kiểm soát không chứa symlink và lưu SHA-256 từng tệp vào `backup_manifest.json` | Khớp SHA-256 & kích thước từng tệp theo manifest |
| **BM25S Lexical Index Manifest** | `data/processed/lexical/bm25s_underthesea/manifest.json` | Ghi nhận SHA-256 manifest vào `backup_manifest.json` (tệp chỉ mục được kiểm chứng lại khi rebuild hoặc đối chiếu) | Đối chiếu SHA-256 với [index_rebuild_and_checksums.md](index_rebuild_and_checksums.md) |
| **Qdrant Vector Collection (`labor_law_chunks`)** | Volume `qdrant_server_storage` ([compose.yaml](../../compose.yaml)) hoặc `data/qdrant_local` | Gọi HTTP Snapshot API (`POST /collections/labor_law_chunks/snapshots`) với Qdrant remote hoặc volume backup khi dừng dịch vụ | Xác nhận `/ready` báo `qdrant_ready: true` và khớp số điểm với `dense_index_manifest.json` |

---

## 2. Quy trình Backup trực tuyến (Zero-copy-corruption trên WAL)

1. Sử dụng CLI chuẩn [backup_restore_drill.py](../../scripts/backup_restore_drill.py):
   ```powershell
   .\.venv\Scripts\python.exe scripts\backup_restore_drill.py backup `
     --db-path data\runtime\app.sqlite3 `
     --backup-dir backups\snapshot-YYYYMMDD-HHMMSS `
     --uploads-dir data\runtime\uploads `
     --bm25-manifest data\processed\lexical\bm25s_underthesea\manifest.json
   ```
2. Không sao chép thủ công `app.sqlite3` bằng `cp`/`Copy-Item` khi tiến trình API đang ghi vào `app.sqlite3-wal` vì bản sao có thể lệch trạng thái trang WAL.
3. Trong Docker Qdrant mode (`remote`):
   - Gọi Qdrant Snapshot API trước khi lấy archive từ volume `qdrant_server_storage`, hoặc tải snapshot `.snapshot` và lưu SHA-256 đi kèm `backup_manifest.json`.

---

## 3. Quy trình Restore & Rollback Fail-Closed

1. Dừng tiến trình ghi API trước khi ghi đè tệp đích (`app.sqlite3` và thư mục uploads).
2. Chạy kiểm chứng checksum và restore nguyên tử (từ `backup_manifest.json` -> tệp staging `.restore_staging` -> xóa sidecar `-wal`/`-shm` cũ -> `os.replace`):
   ```powershell
   .\.venv\Scripts\python.exe scripts\backup_restore_drill.py restore `
     --backup-dir backups\snapshot-YYYYMMDD-HHMMSS `
     --target-db data\runtime\app.sqlite3 `
     --target-uploads data\runtime\uploads
   ```
3. **Cơ chế Fail-closed:** Nếu `database_sha256` hoặc SHA-256 của bất kỳ tệp đính kèm nào lệch với `backup_manifest.json`, hoặc phát hiện đường dẫn traversal `..`, tiến trình restore ném `BackupRestoreError` và thoát mã `1` **trước khi chạm vào `target-db`**.
4. Nếu một trong các hậu kiểm dưới đây thất bại, giữ nguyên bản backup và không đưa API trở lại phục vụ:
   - `integrity_check_ok != true`
   - `foreign_key_violations != []`
   - `alembic_revision != "0003_conversation_owner_id"`
   - `append_only_trigger_verified != true` (trigger `BEFORE UPDATE ON case_fact_revisions` phải chủ động `ABORT`)
   - `row_counts_matched != true` (sai lệch số dòng trên bất kỳ bảng nào trong 10 bảng `METADATA`)

---

## 4. Diễn tập định kỳ (`Backup/Restore Drill`)

Cổng khóa Tuần 15 (`backup_restore_drill_pass == 1.0`) được kiểm chứng tự động bất kỳ lúc nào qua:

```powershell
.\.venv\Scripts\python.exe scripts\backup_restore_drill.py drill
```

Lệnh tạo workspace mẫu đầy đủ 10 bảng (kèm conversation, message, feedback, case, fact revision, attachment UUID), chạy online WAL backup, restore vào đường dẫn tách biệt, và xác nhận `UPDATE case_fact_revisions` vẫn bị chặn bởi trigger append-only.
