"""Universal regression tests for OCR-noise stripping, AI recommendation evaluation, and irrelevant QA suppression."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import select

from app.database import Base, SessionLocal, engine, init_db
from app.models import AiSuggestion, DfdDocument, DfdScreenMapping, DfdVersion, Project, QAClarification, Screen
from app.services.dfd_navigation import (
    _ensure_dfd_questions,
    evaluate_ai_recommendation_for_mapping,
    extract_screen_code_universal,
    has_ocr_noise,
    strip_ocr_noise_from_screen_label,
)
from app.services.navigation_resolver import auto_resolve_clarifications


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def test_ocr_noise_detection_stripping_and_embedded_code() -> None:
    raw1 = "CR_02A.1_Select Mode Tip May 15, 2025 May 14, 2025 sprocket 9:41 More Create Printer Added Delivery 7 details"
    assert has_ocr_noise(raw1) is True
    assert extract_screen_code_universal(raw1) == "cr_02a.1"
    cleaned1 = strip_ocr_noise_from_screen_label(raw1)
    assert "9:41" not in cleaned1
    assert "May 15, 2025" not in cleaned1
    assert "Added Delivery 7" not in cleaned1
    assert cleaned1.startswith("CR_02A.1")

    raw2 = "05 Video Frames Delivery 5 | September 8, 2025 CR_05A_Gallery with Videos May 15, 2025 9:41 More Create Printer"
    assert extract_screen_code_universal(raw2) == "cr_05a"
    assert strip_ocr_noise_from_screen_label(raw2).startswith("CR_05A")

    clean = "ON_06E_Onboarding Step 4"
    assert has_ocr_noise(clean) is False
    assert extract_screen_code_universal(clean) == "on_06e"


def test_ai_recommendation_hierarchy_and_orphaned_cleanup() -> None:
    with SessionLocal() as db:
        proj = Project(name="Universal QA Filter Test", slug="univ-qa-filter", is_active=True)
        db.add(proj)
        db.flush()

        active_sc = Screen(
            project_id=proj.id,
            screen_code="AB_01A",
            figma_node_id="10:1",
            name="AB_01A_Active Dashboard",
        )
        removed_sc = Screen(
            project_id=proj.id,
            screen_code="ZZ_09A",
            figma_node_id="99:9",
            name="ZZ_09A_Removed Screen",
            removed_at=datetime.now(timezone.utc),
            removed_by="qa@test.local",
        )
        db.add_all([active_sc, removed_sc])
        db.flush()

        doc = DfdDocument(project_id=proj.id, name="test.json")
        db.add(doc)
        db.flush()
        ver = DfdVersion(
            project_id=proj.id,
            document_id=doc.id,
            version_no=1,
            filename="test.json",
            file_type="json",
            mime_type="application/json",
            size_bytes=10,
            sha256="abc123",
            storage_path="/tmp/test.json",
            approval_status="draft",
        )
        db.add(ver)
        db.flush()

        # 1. Out-of-scope removed screen mapping must NOT generate a QA question
        m_removed = DfdScreenMapping(
            project_id=proj.id,
            version_id=ver.id,
            dfd_screen_name="ZZ_09A_Removed Screen 9:41 May 15, 2025",
            normalized_name="zz 09a removed screen 9 41 may 15 2025",
            status="unmapped",
        )
        # 2. Confirmed mapping for AB_01A must suppress duplicate unmapped row with same code
        m_confirmed = DfdScreenMapping(
            project_id=proj.id,
            version_id=ver.id,
            dfd_screen_name="AB_01A_Active Dashboard",
            normalized_name="ab 01a active dashboard",
            screen_id=active_sc.id,
            status="confirmed",
        )
        m_dup = DfdScreenMapping(
            project_id=proj.id,
            version_id=ver.id,
            dfd_screen_name="AB_01A_Active Dashboard 9:41",
            normalized_name="ab 01a active dashboard 9 41",
            status="unmapped",
        )
        db.add_all([m_removed, m_confirmed, m_dup])
        db.flush()

        screens = {active_sc.id: active_sc}
        created = _ensure_dfd_questions(
            db,
            ver,
            {m_removed.normalized_name: m_removed, m_confirmed.normalized_name: m_confirmed, m_dup.normalized_name: m_dup},
            [],
            screens,
        )
        db.commit()
        assert created == 0

        # 3. Orphaned OCR question matching removed screen auto-dismisses with audit history
        q_orphan = QAClarification(
            project_id=proj.id,
            question_key="dfd:mapping:05 video delivery 5 september 8 2025 zz 09a removed screen 9 41",
            category="screen_mapping",
            question="Which Figma screen does '05 Video Delivery 5 | September 8, 2025 ZZ_09A_Removed Screen 9:41' correspond to?",
            evidence_json=json.dumps({
                "dfd_screen_name": "05 Video Delivery 5 | September 8, 2025 ZZ_09A_Removed Screen 9:41"
            }),
            status="open",
        )
        # 4. High-confidence non-conflicting AI recommendation auto-resolves
        q_hi = QAClarification(
            project_id=proj.id,
            question_key="dfd:mapping:active dashboard alias",
            category="screen_mapping",
            question="Which Figma screen does 'Active Dashboard Alias' correspond to?",
            evidence_json=json.dumps({"dfd_screen_name": "Active Dashboard Alias"}),
            status="open",
        )
        # 5. Low-confidence AI recommendation stays open
        q_lo = QAClarification(
            project_id=proj.id,
            question_key="dfd:mapping:mystery screen x",
            category="screen_mapping",
            question="Which Figma screen does 'Mystery Screen X' correspond to?",
            evidence_json=json.dumps({"dfd_screen_name": "Mystery Screen X"}),
            status="open",
        )
        db.add_all([q_orphan, q_hi, q_lo])
        db.flush()

        db.add(AiSuggestion(
            project_id=proj.id,
            clarification_id=q_hi.id,
            module="DFD",
            kind="qa_answer",
            target_type="qa_clarification",
            target_ref=str(q_hi.id),
            provider="cursor",
            cache_key="hi-1",
            status="pending",
            confidence=0.92,
            suggested_screen_id=active_sc.id,
            reasoning="Exact functional match with active AB_01A_Active Dashboard.",
        ))
        db.add(AiSuggestion(
            project_id=proj.id,
            clarification_id=q_lo.id,
            module="DFD",
            kind="qa_answer",
            target_type="qa_clarification",
            target_ref=str(q_lo.id),
            provider="cursor",
            cache_key="lo-1",
            status="pending",
            confidence=0.22,
            suggested_screen_id=active_sc.id,
            reasoning="Weak guess.",
        ))
        db.commit()

        # Verify conflict detection
        q_conf = QAClarification(
            project_id=proj.id,
            question_key="dfd:mapping:xx 02a other screen",
            category="screen_mapping",
            question="Which Figma screen does 'XX_02A_Other' correspond to?",
            evidence_json=json.dumps({"dfd_screen_name": "XX_02A_Other"}),
            status="open",
        )
        db.add(q_conf)
        db.flush()
        db.add(AiSuggestion(
            project_id=proj.id,
            clarification_id=q_conf.id,
            module="DFD",
            kind="qa_answer",
            target_type="qa_clarification",
            target_ref=str(q_conf.id),
            provider="cursor",
            cache_key="conf-1",
            status="pending",
            confidence=0.95,
            suggested_screen_id=active_sc.id,
            reasoning="Conflicting code suggestion.",
        ))
        db.commit()

        assert evaluate_ai_recommendation_for_mapping(
            db, proj.id, clarification_id=q_conf.id, dfd_screen_name="XX_02A_Other", screens=screens
        )["recommendation_status"] == "Conflict Detected"

        auto_resolve_clarifications(db, proj.id, actor="system:test-resolver")
        db.refresh(q_orphan)
        db.refresh(q_hi)
        db.refresh(q_lo)
        db.refresh(q_conf)

        assert q_orphan.status == "dismissed"
        assert q_hi.status == "approved"
        assert q_lo.status == "open"
        assert q_conf.status == "open"
