"""Thin CLI for bootstrapping v1.0 alias, staging v2 imports, and promoting reviewed versions."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from vietnamese_labor_law_assistant.ingestion.document_registry import LegalVersionStatus
from vietnamese_labor_law_assistant.ingestion.versioning import (
    CanonicalRegistryV2Store,
    StagingSourceMetadata,
    bootstrap_v1_0_snapshot_into_v2_registry,
    promote_staged_import,
    stage_legal_document_import,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    boot = sub.add_parser("bootstrap-v1", help="Register frozen v1.0 snapshot in v2 store.")
    boot.add_argument("--raw-docx", type=Path, default=Path("data/raw/labor_law.docx"))
    boot.add_argument("--source-meta", type=Path, default=Path("data/raw/source_metadata.json"))
    boot.add_argument(
        "--clauses", type=Path, default=Path("data/processed/labor_law_clauses.jsonl")
    )
    boot.add_argument(
        "--validation-report", type=Path, default=Path("data/processed/validation_report.json")
    )
    boot.add_argument("--v2-store", type=Path, default=Path("data/processed/v2"))

    stg = sub.add_parser("stage", help="Drop a DOCX + metadata JSON into non-canonical staging.")
    stg.add_argument("--docx", type=Path, required=True)
    stg.add_argument("--metadata", type=Path, required=True)
    stg.add_argument("--staging-root", type=Path, default=Path("data/staging"))
    stg.add_argument("--v2-store", type=Path, default=Path("data/processed/v2"))
    stg.add_argument("--sample-size", type=int, default=20)

    promo = sub.add_parser("promote", help="Promote an independently reviewed staged import.")
    promo.add_argument("--staging-dir", type=Path, required=True)
    promo.add_argument("--v2-store", type=Path, default=Path("data/processed/v2"))
    promo.add_argument("--review-csv", type=Path, default=None)
    promo.add_argument("--min-articles", type=int, default=1)
    promo.add_argument(
        "--prior-status",
        type=str,
        default=LegalVersionStatus.SUPERSEDED.value,
        choices=[LegalVersionStatus.SUPERSEDED.value, LegalVersionStatus.PARTIALLY_AMENDED.value],
    )

    args = parser.parse_args()
    store = CanonicalRegistryV2Store(args.v2_store)
    if args.command == "bootstrap-v1":
        res = bootstrap_v1_0_snapshot_into_v2_registry(
            raw_docx_path=args.raw_docx,
            source_metadata_path=args.source_meta,
            clauses_jsonl_path=args.clauses,
            validation_report_path=args.validation_report,
            canonical_store=store,
        )
        print(json.dumps(res.model_dump(mode="json"), ensure_ascii=False, indent=2))
        return 0
    if args.command == "stage":
        meta = StagingSourceMetadata.model_validate_json(args.metadata.read_text(encoding="utf-8"))
        res = stage_legal_document_import(
            input_docx_path=args.docx,
            metadata=meta,
            staging_root=args.staging_root,
            canonical_store=store,
            manual_sample_size=args.sample_size,
        )
        print(json.dumps(res.model_dump(mode="json"), ensure_ascii=False, indent=2))
        return 0

    res = promote_staged_import(
        staging_dir=args.staging_dir,
        canonical_store=store,
        review_csv_path=args.review_csv,
        minimum_reviewed_articles=args.min_articles,
        prior_version_status=LegalVersionStatus(args.prior_status),
    )
    print(json.dumps(res.model_dump(mode="json"), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
