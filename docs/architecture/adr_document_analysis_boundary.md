# ADR: Bounded Area `document_analysis/`, Untrusted Upload Boundary, and Zero Silent OCR

## Status

Accepted (as of `2026-12-07`, anchored to Week-10 commit `054e1d99bf09cb850817edc6ea5d08e4ec51061b`).

## Context

- Through Week 10 (`v1.3`), canonical statutory ingestion (`ingestion/`) parses the verified Vietnamese Labor Code snapshot (`682` chunks) into Qdrant, BM25S, and the canonical JSONL registry, while persistent Case Memory (`api/db_schema.py` via Alembic `0002_case_memory_tables`) already defines `case_documents` with `ON DELETE CASCADE` and UUID-only `stored_filename` constraints.
- User-uploaded contracts and PDFs are **untrusted external inputs**: they may contain spoofed extensions or MIME headers, path traversal strings, ZIP-bombs, XML external entity payloads, encrypted streams, scan-only raster images, garbled font encodings, complex multi-column tables, personal identifying information (PII), or indirect prompt-injection text (`SYSTEM:`, override instructions).
- Reusing `ingestion/` for uploaded files would blur trusted canonical legal sources with untrusted user attachments. Additionally, running silent OCR on scanned PDFs risks fabricated dates/salaries entering deterministic legal rules or calculators.
- Adding `pymupdf` (and explicitly declaring `python-multipart`) updates `uv.lock`, whose `v1.0` checksum is referenced in [final_release_manifest.json](../../evaluation/results/week12/final_release_manifest.json). Per [rules_and_governance.md](../decision_support/rules_and_governance.md) §5.4, historical `v1.0` manifests must remain byte-for-byte untouched.

## Decision

1. **Dedicated Untrusted Bounded Area (`src/vietnamese_labor_law_assistant/document_analysis/`):**
   - Create `document_analysis/` strictly separated from `ingestion/`. Neither `document_analysis/` nor `ingestion/` may import the other.
   - Enforce an acyclic dependency boundary: `document_analysis/` may depend only on Python stdlib, `pydantic`, `structlog`, `python-docx` (`docx`), `PyMuPDF` (`fitz`), `common`, and read-only contracts from `guardrails.provenance` (`UserDocumentRef`, `DocumentExtractionQuality`) and `guardrails.verifier_registry` (`DocumentSourceRecord`). It must never import `ingestion`, `api`, `agent`, `decision_support`, `retrieval`, `calculator`, `generation`, `mcp_servers`, `mcp_clients`, `qdrant_client`, or `openai`.
   - User attachments remain `InputContext` of a case attached via `/api/v1/cases/{case_id}/documents`; do **not** create `RequestMode.DOCUMENT_ANALYSIS`.
2. **Five-State `ExtractionQuality` & Zero Silent OCR Policy:**
   - Adopt `ExtractionQuality` (`OK`, `LOW_CONFIDENCE_LAYOUT`, `GARBLED_TEXT`, `NEEDS_OCR`, `UNSUPPORTED`) paired with deterministic `DocumentFactPolicy`:
     - Only `OK` permits rule-critical fact candidates (always defaulting to `verification_status="UNVERIFIED"` until corroborated).
     - `LOW_CONFIDENCE_LAYOUT` allows reference-only display (`rule_critical_eligible=False`, `requires_user_confirmation=True`).
     - `GARBLED_TEXT`, `NEEDS_OCR`, and `UNSUPPORTED` block automatic fact extraction (`fact_extraction_allowed=False`).
   - Map cleanly to Guardrail v2 `DocumentExtractionQuality` in [provenance.py](../../src/vietnamese_labor_law_assistant/document_analysis/provenance.py) (`OK -> HIGH_TEXT`, 1:1 for `LOW_CONFIDENCE_LAYOUT`, `GARBLED_TEXT`, `NEEDS_OCR`, fail-closed `ValueError` for `UNSUPPORTED`) so low-confidence extractions remain blocked by `FactClaimVerifier` (`DOCUMENT_LOW_QUALITY`).
   - Prohibit any implicit/silent OCR call inside `parser_pdf.py`; scanned PDFs without text layers always return `NEEDS_OCR` with `ocr_attempted=False`.
3. **Twelve-Layer Upload Security, Timeout, PII Hygiene & Prompt-Injection Defense:**
   - Enforce case-insensitive extension allowlist (`.docx`, `.pdf`), MIME/magic-byte validation (`%PDF-`, ZIP + `[Content_Types].xml` + `word/document.xml`), original-filename path-traversal rejection, UUID-only `<uuid4>.<ext>` storage via `is_relative_to(root.resolve())` without symlinks, compressed limit (`10 MB`), streaming ZIP-bomb & XXE defense (counting real decompressed bytes against `50 MB` expanded cap, `<= 1000` entries, `<= 100:1` compression ratio, symlink/traversal/encrypted member checks, `<!DOCTYPE`/`<!ENTITY` rejection), encrypted PDF rejection (`ENCRYPTED_DOCUMENT`), and Windows-safe wall timeout (`ThreadPoolExecutor` with `shutdown(wait=False, cancel_futures=True)` plus cooperative deadlines).
   - Emit only sanitized telemetry (`document_id`, `case_id`, `sha256[:16]`, byte sizes, `extraction_quality`, latency); never log raw uploaded text, PII, or unescaped user filenames.
   - Wrap extracted untrusted text inside escaped `<untrusted_document_data>` delimiters alongside `UNTRUSTED_DOCUMENT_SYSTEM_GUARD`, while keeping verbatim `DocumentEvidence.text` unchanged for Guardrail provenance matching.
   - Fail closed on `deployment_profile == "public"`: reject uploads (`403 PUBLIC_UPLOAD_DISABLED`) until authentication, authorization/ownership, and rate limiting land in Week 15; configure `.dockerignore` to exclude `data/runtime/uploads/`.
4. **Lockfile Supersession (`docs/releases/v1_3_lockfile_manifest.json`):**
   - Add `pymupdf` and `python-multipart` in `pyproject.toml`, update `uv.lock`, and record the authorized active SHA-256 chain in [v1_3_lockfile_manifest.json](../releases/v1_3_lockfile_manifest.json) while keeping historical `final_release_manifest.json` untouched.

## Alternatives Considered

- **Reuse `ingestion/parser.py` for user DOCX uploads:** Rejected because `ingestion/` assumes trusted canonical legal structure (`Điều/Khoản/Điểm`) and would cross the trusted-corpus security boundary.
- **Trigger OCR automatically for scanned PDFs:** Rejected because silent OCR introduces transcription errors into legally sensitive dates and wage figures without user verification.
- **Expose document uploads in `public` deployment profile in Week 11:** Rejected per [rules_and_governance.md](../decision_support/rules_and_governance.md) §4.3 until Week 15 public security controls are implemented.

## Verification & Rollback Plan

- **Verification:** Mirrored offline tests in `tests/unit/document_analysis/`, `tests/unit/api/test_document_routes.py`, `tests/unit/api/test_case_repository.py`, `tests/unit/evaluation/test_case_document_analysis.py`, end-to-end SQLite + Alembic + `TestClient` + Guardrail v2 integration test `tests/integration/test_week11_document_upload_lifecycle.py`, deterministic 30-case Week-11 verifier `scripts/verify_v1_3_week11_documents.py` (`6/6` LOCKED gates), `run_project_quality_gate.py`, and full `v1.0–v1.3` regression scripts.
- **Rollback Plan:** Because no schema migration is required beyond existing `0002_case_memory_tables`, reverting Week 11 cleanly restores pre-Week-11 dependencies (`git checkout` `pyproject.toml`, `uv.lock`, `v1_3_lockfile_manifest.json`) and removes `document_analysis/`, `api/document_routes.py`, and `data/runtime/uploads/` without modifying SQLite schema.
