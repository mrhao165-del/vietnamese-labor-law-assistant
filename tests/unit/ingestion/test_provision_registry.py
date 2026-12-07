from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.ingestion.identifiers import (
    build_chunk_id,
    build_provision_id,
    calculate_content_sha256,
)
from vietnamese_labor_law_assistant.ingestion.models import LegalChunk
from vietnamese_labor_law_assistant.ingestion.provision_registry import (
    CanonicalProvisionRegistry,
    ProvisionRegistryError,
    build_versioned_entities_from_chunks,
)


def _sample_chunk(text: str, *, seg: int = 0) -> LegalChunk:
    return LegalChunk(
        chunk_id=build_chunk_id("vn_bll_2019", 35, 1, None, seg, "clause"),
        document_id="vn_bll_2019",
        document_name="Bộ luật Lao động 2019",
        article_number=35,
        clause_number=1,
        content=text,
        data_snapshot_date=date(2026, 7, 10),
        source_file="data/raw/labor_law.docx",
        source_block_start=10 + seg,
        source_block_end=10 + seg,
        content_sha256=calculate_content_sha256(text),
        chunk_type="clause",
        segment_index=seg,
    )


def test_provision_registry_prevents_collisions_and_links_supersession(tmp_path: Path) -> None:
    reg = CanonicalProvisionRegistry()
    p1, pv1, c1 = build_versioned_entities_from_chunks(
        [_sample_chunk("1. Báo trước ít nhất 45 ngày.")],
        document_version_id="vn_bll_2019@2021-01-01",
        valid_from=date(2021, 1, 1),
        preserve_legacy_chunk_ids=True,
    )
    p2, pv2, c2 = build_versioned_entities_from_chunks(
        [_sample_chunk("1. Báo trước ít nhất 60 ngày.")],
        document_version_id="vn_bll_2019@2027-01-01",
        valid_from=date(2027, 1, 1),
        preserve_legacy_chunk_ids=False,
    )

    assert p1 == p2
    assert c1[0].chunk_id != c2[0].chunk_id
    assert reg.detect_chunk_id_collisions([*c1, *c2]) == []

    reg.register_version_entities(p1, pv1, c1)
    reg.register_version_entities(p2, pv2, c2)
    reg.link_supersession(
        prior_provision_version_id=pv1[0].provision_version_id,
        new_provision_version_id=pv2[0].provision_version_id,
        valid_to=date(2027, 1, 1),
    )

    resolved = reg.resolve_legacy_chunk_id(c1[0].legacy_chunk_id or "")
    assert resolved is not None and resolved.chunk_id == c1[0].chunk_id

    lineage = reg.get_provision_lineage(build_provision_id("vn_bll_2019", 35, 1))
    assert len(lineage) == 2
    assert lineage[0].amended_by == (pv2[0].provision_version_id,)
    assert lineage[0].valid_to == date(2027, 1, 1)
    assert lineage[1].supersedes == (pv1[0].provision_version_id,)

    with pytest.raises(ProvisionRegistryError) as dup:
        reg.register_version_entities(p1, pv1, c1)
    assert dup.value.code == "DUPLICATE_PROVISION_VERSION"

    save_dir = tmp_path / "prov_reg"
    reg.save(save_dir)
    loaded = CanonicalProvisionRegistry.load(save_dir)
    assert len(loaded.list_chunks()) == 2
    assert loaded.resolve_legacy_chunk_id(c1[0].legacy_chunk_id or "") is not None
