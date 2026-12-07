"""Offline unit tests for thin Case Memory HTTP routes in api.case_routes."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from vietnamese_labor_law_assistant.api.case_repository import CaseRepository
from vietnamese_labor_law_assistant.api.conversation_repository import ConversationRepository
from vietnamese_labor_law_assistant.api.dependencies import (
    get_case_repository,
    get_conversation_repository,
)
from vietnamese_labor_law_assistant.api.main import create_app
from vietnamese_labor_law_assistant.common.settings import Settings
from vietnamese_labor_law_assistant.decision_support.case_merge import (
    FactRevisionSourceType,
    IncomingCaseFact,
)
from vietnamese_labor_law_assistant.decision_support.enums import AssertionMode
from vietnamese_labor_law_assistant.decision_support.models import SourceSpan


class _ReadyScorer:
    @property
    def is_ready(self) -> bool:
        return True

    def warmup(self) -> None:
        return None


def _build_app(tmp_path: Path, *, deployment_profile: str = "local"):
    db_path = tmp_path / f"{deployment_profile}.sqlite3"
    conv_repo = ConversationRepository(db_path)
    conv_repo.initialize()
    case_repo = CaseRepository(
        db_path,
        deployment_profile=deployment_profile,  # type: ignore[arg-type]
    )
    settings = Settings(
        app_db_path=db_path,
        deployment_profile=deployment_profile,  # type: ignore[arg-type]
    )
    app = create_app(settings, semantic_scorer=_ReadyScorer())
    app.dependency_overrides[get_conversation_repository] = lambda: conv_repo
    app.dependency_overrides[get_case_repository] = lambda: case_repo
    return TestClient(app), conv_repo, case_repo


def test_case_routes_crud_facts_correction_link_and_delete(tmp_path: Path) -> None:
    client, conv_repo, case_repo = _build_app(tmp_path)
    conv = conv_repo.create_conversation("Linked Conversation")

    with client:
        created = client.post("/api/v1/cases", json={"title": "Tranh chấp hợp đồng"})
        assert created.status_code == 201
        case_id = created.json()["id"]

        listed = client.get("/api/v1/cases")
        assert listed.status_code == 200 and listed.json()[0]["id"] == case_id

        linked = client.post(f"/api/v1/cases/{case_id}/conversations/{conv['id']}")
        assert linked.status_code == 204
        assert client.post(f"/api/v1/cases/{case_id}/conversations/missing-conv").status_code == 404

        # Seed conflicting revisions through repository, then resolve via POST /facts/correct.
        case_repo.append_fact_revisions(
            case_id,
            [
                IncomingCaseFact(
                    fact_id="CF-1",
                    fact_key="CONTRACT_TYPE",
                    fact_type="ENUM",
                    raw_value="không xác định thời hạn",
                    normalized_value="INDEFINITE",
                    assertion_mode=AssertionMode.EXPLICIT,
                    source_type=FactRevisionSourceType.USER_MESSAGE,
                    source_ref="user_message:r1",
                    source_span=SourceSpan(
                        start_offset=0, end_offset=23, text="không xác định thời hạn"
                    ),
                )
            ],
        )
        case_repo.append_fact_revisions(
            case_id,
            [
                IncomingCaseFact(
                    fact_id="CF-2",
                    fact_key="CONTRACT_TYPE",
                    fact_type="ENUM",
                    raw_value="hợp đồng 12 tháng",
                    normalized_value="FIXED_TERM_12_TO_36_MONTHS",
                    assertion_mode=AssertionMode.EXPLICIT,
                    source_type=FactRevisionSourceType.USER_MESSAGE,
                    source_ref="user_message:r2",
                    source_span=SourceSpan(start_offset=0, end_offset=17, text="hợp đồng 12 tháng"),
                )
            ],
        )

        facts_all = client.get(f"/api/v1/cases/{case_id}/facts?active_only=false")
        assert facts_all.status_code == 200 and len(facts_all.json()) == 3

        bad_span = client.post(
            f"/api/v1/cases/{case_id}/facts/correct",
            json={
                "fact_key": "CONTRACT_TYPE",
                "raw_value": "thử việc",
                "normalized_value": "PROBATION",
                "source_text": "không chứa cụm kia",
            },
        )
        assert bad_span.status_code == 422

        corrected = client.post(
            f"/api/v1/cases/{case_id}/facts/correct",
            json={
                "fact_key": "CONTRACT_TYPE",
                "raw_value": "hợp đồng 24 tháng",
                "normalized_value": "FIXED_TERM_12_TO_36_MONTHS",
                "fact_type": "ENUM",
                "source_text": "Chốt lại là hợp đồng 24 tháng nhé.",
            },
        )
        assert corrected.status_code == 200
        assert corrected.json()["open_conflicts"] == []
        assert len(corrected.json()["active_revisions"]) == 1

        detail = client.get(f"/api/v1/cases/{case_id}")
        assert detail.status_code == 200
        assert detail.json()["case"]["conversation_ids"] == [conv["id"]]

        timeline_resp = client.get(f"/api/v1/cases/{case_id}/timeline")
        assert timeline_resp.status_code == 200
        assert timeline_resp.json()["case_id"] == case_id

        assert client.delete(f"/api/v1/cases/{case_id}").status_code == 204
        assert client.delete(f"/api/v1/cases/{case_id}").status_code == 404
        assert client.get(f"/api/v1/cases/{case_id}").status_code == 404
        assert client.get(f"/api/v1/cases/{case_id}/facts").status_code == 404
        assert client.get(f"/api/v1/cases/{case_id}/timeline").status_code == 404


def test_case_routes_enforce_public_profile_ownership(tmp_path: Path) -> None:
    client, _, _ = _build_app(tmp_path, deployment_profile="public")
    with client:
        denied = client.post("/api/v1/cases", json={"title": "Không có chủ"})
        assert denied.status_code == 403
        assert denied.json()["error_code"] == "CASE_OWNERSHIP_FORBIDDEN"

        created = client.post(
            "/api/v1/cases",
            json={"title": "Hồ sơ của User A"},
            headers={"X-Owner-ID": "user-a"},
        )
        assert created.status_code == 201
        case_id = created.json()["id"]

        cross = client.get(f"/api/v1/cases/{case_id}", headers={"X-Owner-ID": "user-b"})
        assert cross.status_code == 403
        cross_tl = client.get(f"/api/v1/cases/{case_id}/timeline", headers={"X-Owner-ID": "user-b"})
        assert cross_tl.status_code == 403
        assert (
            client.get(f"/api/v1/cases/{case_id}", headers={"X-Owner-ID": "user-a"}).status_code
            == 200
        )
        assert (
            client.get(
                f"/api/v1/cases/{case_id}/timeline", headers={"X-Owner-ID": "user-a"}
            ).status_code
            == 200
        )
