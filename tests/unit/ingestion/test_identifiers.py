from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.ingestion.identifiers import (
    build_chunk_id,
    build_provision_id,
    build_provision_version_id,
    build_versioned_chunk_id,
    calculate_content_sha256,
    calculate_file_sha256,
)


def test_ids_and_hashes_are_deterministic(tmp_path: Path) -> None:
    path = tmp_path / "source.txt"
    path.write_text("Nội dung", encoding="utf-8")
    identifier = build_chunk_id("law", 1, 2, None, 0, "clause")
    assert identifier == build_chunk_id("law", 1, 2, None, 0, "clause")
    assert identifier != build_chunk_id("law", 1, 3, None, 0, "clause")
    assert len(calculate_content_sha256("Nội dung")) == 64
    assert calculate_file_sha256(path) == calculate_file_sha256(path)


def test_v2_provision_and_versioned_chunk_ids_prevent_collisions() -> None:
    p1 = build_provision_id("vn_bll_2019", 35, 1, "A")
    p1_lower = build_provision_id("vn_bll_2019", 35, 1, "a")
    p_other_doc = build_provision_id("vn_nd_145_2020", 35, 1, "a")
    assert p1.startswith("llp_")
    assert p1 == p1_lower
    assert p1 != p_other_doc

    pv1 = build_provision_version_id("vn_bll_2019@2021-01-01", p1)
    pv2 = build_provision_version_id("vn_bll_2019@2027-01-01", p1)
    assert pv1.startswith("llpv_")
    assert len(pv1) == 37
    assert pv1 != pv2

    c1 = build_versioned_chunk_id("vn_bll_2019@2021-01-01", pv1, 0, "clause")
    c2 = build_versioned_chunk_id("vn_bll_2019@2027-01-01", pv2, 0, "clause")
    c1_seg1 = build_versioned_chunk_id("vn_bll_2019@2021-01-01", pv1, 1, "clause")
    assert c1.startswith("llv2_")
    assert len({c1, c2, c1_seg1}) == 3

    with pytest.raises(ValueError):
        build_provision_id("", 1)
    with pytest.raises(ValueError):
        build_provision_id("law", 0)
    with pytest.raises(ValueError):
        build_provision_id("law", 1, 0)
    with pytest.raises(ValueError):
        build_versioned_chunk_id("v1", pv1, -1, "clause")
